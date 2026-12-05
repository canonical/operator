# Copyright 2021 Canonical Ltd.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
# http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Client for the Pebble API.

This module provides a way to interact with Pebble, including:

- :class:`~ops.pebble.Client`; communicates directly with the Pebble API.
- :class:`~ops.pebble.Layer` class to define Pebble configuration layers,
  including:

  - :class:`~ops.pebble.Check` class to represent Pebble checks.
  - :class:`~ops.pebble.LogTarget` class to represent Pebble log targets.
  - :class:`~ops.pebble.Service` class to represent Pebble service descriptions.

For a command-line interface for local testing, see ``test/pebble_cli.py``.

  See more: `Pebble documentation <https://ubuntu.com/docs/pebble/>`_
"""

from __future__ import annotations

import binascii
import builtins
import codecs
import contextlib
import copy
import dataclasses
import datetime
import email.message
import email.parser
import email.utils
import enum
import http.client
import io
import json
import logging
import os
import pathlib
import select
import shutil
import signal
import socket
import sys
import tempfile
import threading
import time
import typing
import urllib.error
import urllib.parse
import urllib.request
import warnings
from collections.abc import Callable, Collection, Generator, Iterable, Mapping, Sequence
from typing import (
    IO,
    TYPE_CHECKING,
    Any,
    AnyStr,
    BinaryIO,
    ClassVar,
    Generic,
    Literal,
    Protocol,
    TextIO,
    TypeAlias,
    TypedDict,
)

import websocket

from ._private import timeconv, tracer, yaml

# Public as these are used in the Container.add_layer signature
ServiceDict = typing.TypedDict(
    'ServiceDict',
    {
        'summary': str,
        'description': str,
        'startup': str,
        'override': str,
        'command': str,
        'after': Sequence[str],
        'before': Sequence[str],
        'requires': Sequence[str],
        'environment': dict[str, str],
        'user': str,
        'user-id': int | None,
        'group': str,
        'group-id': int | None,
        'working-dir': str,
        'on-success': str,
        'on-failure': str,
        'on-check-failure': dict[str, Any],
        'backoff-delay': str,
        'backoff-factor': float | None,
        'backoff-limit': str,
        'kill-delay': str | None,
    },
    total=False,
)

HttpDict = typing.TypedDict('HttpDict', {'url': str, 'headers': dict[str, str]}, total=False)
TcpDict = typing.TypedDict('TcpDict', {'port': int, 'host': str}, total=False)
ExecDict = typing.TypedDict(
    'ExecDict',
    {
        'command': str,
        # see JujuVersion.supports_exec_service_context
        'service-context': str,
        'environment': dict[str, str],
        'user-id': int | None,
        'user': str,
        'group-id': int | None,
        'group': str,
        'working-dir': str,
    },
    total=False,
)

CheckDict = typing.TypedDict(
    'CheckDict',
    {
        'override': str,
        'level': 'CheckLevel | str',
        'startup': Literal['', 'enabled', 'disabled'],
        'period': str | None,
        'timeout': str | None,
        'http': HttpDict | None,
        'tcp': TcpDict | None,
        'exec': ExecDict | None,
        'threshold': int | None,
    },
    total=False,
)

# In Python 3.11+ 'services' and 'labels' should be NotRequired, and total=True.
LogTargetDict = typing.TypedDict(
    'LogTargetDict',
    {
        'override': Literal['merge'] | Literal['replace'],
        'type': Literal['loki', 'opentelemetry'],
        'location': str,
        'services': list[str],
        'labels': dict[str, str],
    },
    total=False,
)

LayerDict = typing.TypedDict(
    'LayerDict',
    {
        'summary': str,
        'description': str,
        'services': dict[str, ServiceDict],
        'checks': dict[str, CheckDict],
        'log-targets': dict[str, LogTargetDict],
    },
    total=False,
)

PlanDict = typing.TypedDict(
    'PlanDict',
    {
        'services': dict[str, ServiceDict],
        'checks': dict[str, CheckDict],
        'log-targets': dict[str, LogTargetDict],
    },
    total=False,
)

LocalIdentityDict = typing.TypedDict('LocalIdentityDict', {'user-id': int})
BasicIdentityDict = typing.TypedDict('BasicIdentityDict', {'password': str})
IdentityDict = typing.TypedDict(
    'IdentityDict',
    {
        # NOTE: ensure <IdentityAccessLiterals> are kept up to date in all locations
        'access': "IdentityAccess | Literal['untrusted', 'metrics', 'read', 'admin']",
        'local': 'NotRequired[LocalIdentityDict]',
        'basic': 'NotRequired[BasicIdentityDict]',
    },
)


_AuthDict = TypedDict(
    '_AuthDict',
    {
        'permissions': str | None,
        'user-id': int | None,
        'user': str | None,
        'group-id': int | None,
        'group': str | None,
        'path': str | None,
        'make-dirs': bool | None,
        'make-parents': bool | None,
    },
    total=False,
)

_ServiceInfoDict = TypedDict(
    '_ServiceInfoDict',
    {'startup': str, 'current': str, 'name': str},
)

# Callback types for _MultiParser header and body handlers


class _BodyHandler(Protocol):
    def __call__(self, data: bytearray, done: bool = False) -> None: ...


_HeaderHandler: TypeAlias = Callable[[bytearray], None]

# tempfile.NamedTemporaryFile has an odd interface because of that
# 'name' attribute, so we need to make a Protocol for it.


class _Tempfile(Protocol):
    name: str

    def write(self, data: bytearray, /) -> int: ...

    def close(self) -> None: ...


class _FileLikeIO(Protocol[typing.AnyStr]):  # That also covers TextIO and BytesIO
    def read(self, n: int = ..., /) -> typing.AnyStr: ...  # for BinaryIO

    def write(self, s: typing.AnyStr, /) -> int: ...

    def __enter__(self) -> typing.IO[typing.AnyStr]: ...


_AnyStrFileLikeIO: TypeAlias = _FileLikeIO[bytes] | _FileLikeIO[str]
_TextOrBinaryIO: TypeAlias = TextIO | BinaryIO
_IOSource: TypeAlias = str | bytes | _AnyStrFileLikeIO

_SystemInfoDict = TypedDict('_SystemInfoDict', {'version': str})

if TYPE_CHECKING:
    from typing_extensions import NotRequired

    _CheckInfoDict = TypedDict(
        '_CheckInfoDict',
        {
            'name': str,
            'level': NotRequired[str],
            'startup': NotRequired[Literal['enabled', 'disabled']],
            'status': str,
            'successes': NotRequired[int],
            'failures': NotRequired[int],
            'threshold': int,
            'change-id': NotRequired[str],
        },
    )
    _FileInfoDict = TypedDict(
        '_FileInfoDict',
        {
            'path': str,
            'name': str,
            'size': NotRequired[int | None],
            'permissions': str,
            'last-modified': str,
            'user-id': NotRequired[int | None],
            'user': NotRequired[str | None],
            'group-id': NotRequired[int | None],
            'group': NotRequired[str | None],
            'type': str,
        },
    )

    _ProgressDict = TypedDict('_ProgressDict', {'label': str, 'done': int, 'total': int})
    _TaskDict = TypedDict(
        '_TaskDict',
        {
            'id': str,
            'kind': str,
            'summary': str,
            'status': str,
            'log': NotRequired[list[str] | None],
            'progress': _ProgressDict,
            'spawn-time': str,
            'ready-time': NotRequired[str | None],
            'data': NotRequired[dict[str, Any] | None],
        },
    )
    _ChangeDict = TypedDict(
        '_ChangeDict',
        {
            'id': str,
            'kind': str,
            'summary': str,
            'status': str,
            'ready': bool,
            'spawn-time': str,
            'tasks': NotRequired[list[_TaskDict] | None],
            'err': NotRequired[str | None],
            'ready-time': NotRequired[str | None],
            'data': NotRequired[dict[str, Any] | None],
        },
    )

    _Error = TypedDict('_Error', {'kind': str, 'message': str})
    _Item = TypedDict('_Item', {'path': str, 'error': NotRequired[_Error]})
    _FilesResponse = TypedDict('_FilesResponse', {'result': list[_Item]})

    _WarningDict = TypedDict(
        '_WarningDict',
        {
            'message': str,
            'first-added': str,
            'last-added': str,
            'last-shown': NotRequired[str | None],
            'expire-after': str,
            'repeat-after': str,
        },
    )

    _NoticeDict = TypedDict(
        '_NoticeDict',
        {
            'id': str,
            'user-id': NotRequired[int | None],
            'type': str,
            'key': str,
            'first-occurred': str,
            'last-occurred': str,
            'last-repeated': str,
            'occurrences': int,
            'last-data': NotRequired[dict[str, str] | None],
            'repeat-after': NotRequired[str],
            'expire-after': NotRequired[str],
        },
    )


class _WebSocket(Protocol):
    sock: socket.socket | None

    def connect(self, url: str, socket: socket.socket) -> None: ...

    def shutdown(self) -> None: ...

    def send(self, payload: str) -> int | None: ...

    def send_binary(self, payload: bytes) -> int | None: ...

    def recv(self) -> str | bytes: ...


logger: logging.Logger = logging.getLogger(__name__)


class _NotProvidedFlag:
    pass


_not_provided = _NotProvidedFlag()


class _UnixSocketConnection(http.client.HTTPConnection):
    """Implementation of HTTPConnection that connects to a named Unix socket."""

    def __init__(
        self, host: str, socket_path: str, timeout: _NotProvidedFlag | float = _not_provided
    ):
        if timeout is _not_provided:
            super().__init__(host)
        else:
            assert isinstance(timeout, (int, float)), timeout  # type guard for pyright
            super().__init__(host, timeout=timeout)
        self.socket_path = socket_path

    def connect(self) -> None:
        """Override connect to use Unix socket (instead of TCP socket)."""
        if not hasattr(socket, 'AF_UNIX'):
            raise NotImplementedError(f'Unix sockets not supported on {sys.platform}')
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.connect(self.socket_path)
        if self.timeout is not _not_provided:
            self.sock.settimeout(self.timeout)


class _UnixSocketHandler(urllib.request.AbstractHTTPHandler):
    """Implementation of HTTPHandler that uses a named Unix socket."""

    def __init__(self, socket_path: str):
        super().__init__()
        self.socket_path = socket_path

    def http_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
        """Override http_open to use a Unix socket connection (instead of TCP)."""
        return self.do_open(
            _UnixSocketConnection,  # type:ignore
            req,
            socket_path=self.socket_path,
        )


def _format_timeout(timeout: float) -> str:
    """Format timeout for use in the Pebble API.

    The format is in seconds with a millisecond resolution and an 's' suffix,
    as accepted by the Pebble API (which uses Go's time.ParseDuration).
    """
    return f'{timeout:.3f}s'


def _start_thread(target: Callable[..., Any], *args: Any, **kwargs: Any) -> threading.Thread:
    """Helper to simplify starting a thread.

    The thread is marked as daemon so that exec I/O threads can never keep
    the interpreter alive at exit, even when teardown is missed (for
    example, if wait() is never called and the server holds the websockets
    open).
    """
    thread = threading.Thread(target=target, args=args, kwargs=kwargs, daemon=True)
    thread.start()
    return thread


def _force_close_websocket(ws: _WebSocket) -> None:
    """Close a websocket so that reads and writes blocked on it unblock.

    ``WebSocket.shutdown()`` only closes the socket's file descriptor, and
    closing a socket doesn't wake up other threads that are blocked in
    ``recv()`` on the same socket; an OS-level shutdown of the connection
    does.

    This reaches into websocket-client's ``WebSocket.sock`` (the underlying
    ``socket.socket``) because the library exposes no public way to shut the
    connection down without first closing the fd.
    """
    sock = ws.sock
    if sock is not None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass  # Already disconnected or closed.
    ws.shutdown()


class Error(Exception):
    """Base class of most errors raised by the Pebble client."""

    def __repr__(self):
        return f'<{type(self).__module__}.{type(self).__name__} {self.args}>'


class TimeoutError(TimeoutError, Error):
    """Raised when a polling timeout occurs."""


class ConnectionError(Error):
    """Raised when the Pebble client can't connect to the socket.

    This is also raised if the connection fails or times out before Pebble's
    response is complete.
    """


class _ConnectionTimeoutError(ConnectionError, builtins.TimeoutError):
    """Raised when a request to Pebble times out.

    This is also a built-in ``TimeoutError``, because :meth:`Client.wait_change`
    needs to tell a timeout apart from losing the connection.
    """


def _wrap_response_error(e: OSError | http.client.HTTPException) -> ConnectionError:
    """Return the ConnectionError to raise for an error reading a response from Pebble."""
    cls = _ConnectionTimeoutError if isinstance(e, builtins.TimeoutError) else ConnectionError
    return cls(f'{type(e).__name__} - {e}')


class ProtocolError(Error):
    """Raised when there's a higher-level protocol error talking to Pebble."""


class PathError(Error):
    """Raised when there's an error with a specific path."""

    kind: typing.Literal['not-found', 'permission-denied', 'generic-file-error']
    """Short string representing the kind of error."""

    message: str
    """Human-readable error message from the API."""

    def __init__(self, kind: str, message: str):
        """This shouldn't be instantiated directly."""
        self.kind = kind  # type: ignore
        self.message = message

    def __str__(self):
        return f'{self.kind} - {self.message}'

    def __repr__(self):
        return f'PathError({self.kind!r}, {self.message!r})'


class APIError(Error):
    """Raised when an HTTP API error occurs talking to the Pebble server."""

    body: dict[str, Any]
    """Body of the HTTP response, parsed as JSON."""

    code: int
    """HTTP status code."""

    status: str
    """HTTP status string (reason)."""

    message: str
    """Human-readable error message from the API."""

    def __init__(self, body: dict[str, Any], code: int, status: str, message: str):
        """This shouldn't be instantiated directly."""
        super().__init__(message)  # Makes str(e) return message
        self.body = body
        self.code = code
        self.status = status
        self.message = message

    def __repr__(self):
        return f'APIError({self.body!r}, {self.code!r}, {self.status!r}, {self.message!r})'


class ChangeError(Error):
    """Raised by actions when a change is ready but has an error."""

    err: str
    """Human-readable error message."""

    change: Change
    """Change object associated with this error."""

    def __init__(self, err: str, change: Change):
        """This shouldn't be instantiated directly."""
        self.err = err
        self.change = change

    def __str__(self):
        parts = [self.err]

        # Append any task logs to the error message
        for i, task in enumerate(self.change.tasks):
            if not task.log:
                continue
            parts.append(f'\n----- Logs from task {i} -----\n')
            parts.append('\n'.join(task.log))

        if len(parts) > 1:
            parts.append('\n-----')

        return ''.join(parts)

    def __repr__(self):
        return f'ChangeError({self.err!r}, {self.change!r})'


class ExecError(Error, Generic[AnyStr]):
    """Raised when a :meth:`Client.exec` command returns a non-zero exit code."""

    STR_MAX_OUTPUT = 1024
    """Maximum number of characters that stdout/stderr are truncated to in ``__str__``."""

    command: list[str]
    """Command line of command being executed."""

    exit_code: int
    """The process's exit code. Because this is an error, this will always be non-zero."""

    stdout: AnyStr | None
    """Standard output from the process.

    If :meth:`ExecProcess.wait_output` was being called, this is the captured
    stdout as a str (or bytes if encoding was None). If :meth:`ExecProcess.wait`
    was being called, this is None.
    """

    stderr: AnyStr | None
    """Standard error from the process.

    If :meth:`ExecProcess.wait_output` was being called and ``combine_stderr``
    was ``False``, this is the captured stderr as a str (or bytes if encoding was
    None). If :meth:`ExecProcess.wait` was being called or ``combine_stderr``
    was ``True``, this is None.
    """

    def __init__(
        self,
        command: list[str],
        exit_code: int,
        stdout: AnyStr | None,
        stderr: AnyStr | None,
    ):
        self.command = command
        self.exit_code = exit_code
        self.stdout = stdout
        self.stderr = stderr

    def __str__(self):
        message = f'non-zero exit code {self.exit_code} executing {self.command[0]!r}'

        for name, out in [('stdout', self.stdout), ('stderr', self.stderr)]:
            if out is None:
                continue
            truncated = ' [truncated]' if len(out) > self.STR_MAX_OUTPUT else ''
            out = out[: self.STR_MAX_OUTPUT]
            message = f'{message}, {name}={out!r}{truncated}'

        return message


class WarningState(enum.Enum):
    """Enum of states for get_warnings() select parameter."""

    ALL = 'all'
    PENDING = 'pending'


class ChangeState(enum.Enum):
    """Enum of states for get_changes() select parameter."""

    ALL = 'all'
    IN_PROGRESS = 'in-progress'
    READY = 'ready'


class SystemInfo:
    """System information object."""

    version: str
    """Version of the Pebble daemon."""

    def __init__(self, version: str):
        self.version = version

    @classmethod
    def from_dict(cls, d: _SystemInfoDict) -> SystemInfo:
        """Create new SystemInfo object from dict parsed from JSON."""
        return cls(version=d['version'])

    def __repr__(self):
        return f'SystemInfo(version={self.version!r})'


class Warning:
    """Warning object."""

    message: str
    """Human-readable warning message."""

    first_added: datetime.datetime
    """Time the warning was first added."""

    last_added: datetime.datetime
    """Time the warning was last added."""

    last_shown: datetime.datetime | None
    """Time the warning was last shown, or ``None`` if it hasn't been shown."""

    expire_after: str
    """Duration after which the warning expires, for example ``'672h0m0s'``."""

    repeat_after: str
    """Duration after which the warning is shown again, for example ``'24h0m0s'``."""

    def __init__(
        self,
        message: str,
        first_added: datetime.datetime,
        last_added: datetime.datetime,
        last_shown: datetime.datetime | None,
        expire_after: str,
        repeat_after: str,
    ):
        self.message = message
        self.first_added = first_added
        self.last_added = last_added
        self.last_shown = last_shown
        self.expire_after = expire_after
        self.repeat_after = repeat_after

    @classmethod
    def from_dict(cls, d: _WarningDict) -> Warning:
        """Create new Warning object from dict parsed from JSON."""
        return cls(
            message=d['message'],
            first_added=timeconv.parse_rfc3339(d['first-added']),
            last_added=timeconv.parse_rfc3339(d['last-added']),
            last_shown=(
                timeconv.parse_rfc3339(d['last-shown'])  # type: ignore
                if d.get('last-shown')
                else None
            ),
            expire_after=d['expire-after'],
            repeat_after=d['repeat-after'],
        )

    def __repr__(self):
        return (
            'Warning('
            f'message={self.message!r}, '
            f'first_added={self.first_added!r}, '
            f'last_added={self.last_added!r}, '
            f'last_shown={self.last_shown!r}, '
            f'expire_after={self.expire_after!r}, '
            f'repeat_after={self.repeat_after!r})'
        )


class TaskProgress:
    """Task progress object."""

    label: str
    """Short description of the progress."""

    done: int
    """Number of units completed."""

    total: int
    """Total number of units."""

    def __init__(
        self,
        label: str,
        done: int,
        total: int,
    ):
        self.label = label
        self.done = done
        self.total = total

    @classmethod
    def from_dict(cls, d: _ProgressDict) -> TaskProgress:
        """Create new TaskProgress object from dict parsed from JSON."""
        return cls(
            label=d['label'],
            done=d['done'],
            total=d['total'],
        )

    def __repr__(self):
        return f'TaskProgress(label={self.label!r}, done={self.done!r}, total={self.total!r})'


class TaskID(str):
    """Task ID (a more strongly-typed string)."""

    def __repr__(self):
        return f'TaskID({str(self)!r})'


class Task:
    """Task object."""

    id: TaskID
    """Server-generated ID for this task."""

    kind: str
    """Kind of task, for example ``'exec'`` or ``'start'``."""

    summary: str
    """Human-readable summary of the task."""

    status: str
    """Status of the task, for example ``'Doing'`` or ``'Done'``."""

    log: list[str]
    """Log entries recorded while running the task."""

    progress: TaskProgress
    """Progress of the task."""

    spawn_time: datetime.datetime
    """Time the task was created."""

    ready_time: datetime.datetime | None
    """Time the task finished, or ``None`` if it hasn't finished."""

    data: dict[str, Any]
    """Additional data associated with the task."""

    def __init__(
        self,
        id: TaskID,
        kind: str,
        summary: str,
        status: str,
        log: list[str],
        progress: TaskProgress,
        spawn_time: datetime.datetime,
        ready_time: datetime.datetime | None,
        data: dict[str, Any] | None = None,
    ):
        self.id = id
        self.kind = kind
        self.summary = summary
        self.status = status
        self.log = log
        self.progress = progress
        self.spawn_time = spawn_time
        self.ready_time = ready_time
        self.data = data or {}

    @classmethod
    def from_dict(cls, d: _TaskDict) -> Task:
        """Create new Task object from dict parsed from JSON."""
        return cls(
            id=TaskID(d['id']),
            kind=d['kind'],
            summary=d['summary'],
            status=d['status'],
            log=d.get('log') or [],
            progress=TaskProgress.from_dict(d['progress']),
            spawn_time=timeconv.parse_rfc3339(d['spawn-time']),
            ready_time=(
                timeconv.parse_rfc3339(d['ready-time'])  # type: ignore
                if d.get('ready-time')
                else None
            ),
            data=d.get('data') or {},
        )

    def __repr__(self):
        return (
            'Task('
            f'id={self.id!r}, '
            f'kind={self.kind!r}, '
            f'summary={self.summary!r}, '
            f'status={self.status!r}, '
            f'log={self.log!r}, '
            f'progress={self.progress!r}, '
            f'spawn_time={self.spawn_time!r}, '
            f'ready_time={self.ready_time!r}, '
            f'data={self.data!r})'
        )


class ChangeID(str):
    """Change ID (a more strongly-typed string)."""

    def __repr__(self):
        return f'ChangeID({str(self)!r})'


class Change:
    """Change object."""

    id: ChangeID
    """Server-generated ID for this change."""

    kind: str
    """Kind of change, for example ``'exec'`` or ``'replan'``."""

    summary: str
    """Human-readable summary of the change."""

    status: str
    """Status of the change, for example ``'Doing'`` or ``'Done'``."""

    tasks: list[Task]
    """Tasks that make up the change."""

    ready: bool
    """Whether the change has finished."""

    err: str | None
    """Error message if the change failed, or ``None`` otherwise."""

    spawn_time: datetime.datetime
    """Time the change was created."""

    ready_time: datetime.datetime | None
    """Time the change finished, or ``None`` if it hasn't finished."""

    data: dict[str, Any]
    """Additional data associated with the change."""

    def __init__(
        self,
        id: ChangeID,
        kind: str,
        summary: str,
        status: str,
        tasks: list[Task],
        ready: bool,
        err: str | None,
        spawn_time: datetime.datetime,
        ready_time: datetime.datetime | None,
        data: dict[str, Any] | None = None,
    ):
        self.id = id
        self.kind = kind
        self.summary = summary
        self.status = status
        self.tasks = tasks
        self.ready = ready
        self.err = err
        self.spawn_time = spawn_time
        self.ready_time = ready_time
        self.data = data or {}

    @classmethod
    def from_dict(cls, d: _ChangeDict) -> Change:
        """Create new Change object from dict parsed from JSON."""
        return cls(
            id=ChangeID(d['id']),
            kind=d['kind'],
            summary=d['summary'],
            status=d['status'],
            tasks=[Task.from_dict(t) for t in d.get('tasks') or []],
            ready=d['ready'],
            err=d.get('err'),
            spawn_time=timeconv.parse_rfc3339(d['spawn-time']),
            ready_time=(
                timeconv.parse_rfc3339(d['ready-time'])  # type: ignore
                if d.get('ready-time')
                else None
            ),
            data=d.get('data') or {},
        )

    def __repr__(self):
        return (
            'Change('
            f'id={self.id!r}, '
            f'kind={self.kind!r}, '
            f'summary={self.summary!r}, '
            f'status={self.status!r}, '
            f'tasks={self.tasks!r}, '
            f'ready={self.ready!r}, '
            f'err={self.err!r}, '
            f'spawn_time={self.spawn_time!r}, '
            f'ready_time={self.ready_time!r}, '
            f'data={self.data!r})'
        )


def _without_nulls(raw: Mapping[str, Any] | None) -> dict[str, Any]:
    """Return a copy of raw without its null values.

    A key with nothing after it in YAML, such as a bare ``services:`` header,
    is null once loaded. Pebble treats that the same as leaving the key out.
    Only the top level is changed: nulls inside a value, such as in a
    service's ``environment``, are kept as given.
    """
    return {k: v for k, v in (raw or {}).items() if v is not None}


def _get_unknown_fields(dct: Mapping[str, Any], known: Collection[str]) -> dict[str, Any]:
    """Return a copy of the keys of a layer dict that aren't modelled.

    Pebble adds layer fields over time. These are kept so that they are
    passed back to Pebble (and out of ``to_dict``) rather than silently
    dropped.
    """
    return {key: copy.deepcopy(value) for key, value in dct.items() if key not in known}


class Plan:
    """Represents the effective Pebble configuration.

    A plan is the combined layer configuration. The layer configuration is
    documented at
    https://ubuntu.com/docs/pebble/reference/layer-specification/
    """

    # The fields that are modelled. Any others are kept as they are.
    _FIELDS: ClassVar[frozenset[str]] = frozenset({'services', 'checks', 'log-targets'})

    _services: dict[str, Service]
    _checks: dict[str, Check]
    _log_targets: dict[str, LogTarget]
    _unknown_fields: dict[str, Any]

    def __init__(self, raw: str | PlanDict | None = None):
        if isinstance(raw, str):
            loaded: Mapping[str, Any] | None = yaml.safe_load(raw)
        else:
            loaded = raw
        d = typing.cast('PlanDict', _without_nulls(loaded))

        self._raw = raw
        self._services = {
            name: Service(name, service) for name, service in d.get('services', {}).items()
        }
        self._checks = {name: Check(name, check) for name, check in d.get('checks', {}).items()}
        self._log_targets = {
            name: LogTarget(name, target) for name, target in d.get('log-targets', {}).items()
        }
        self._unknown_fields = _get_unknown_fields(d, self._FIELDS)

    @property
    def services(self) -> dict[str, Service]:
        """This plan's services mapping (maps service name to Service).

        This property is currently read-only.
        """
        return self._services

    @property
    def checks(self) -> dict[str, Check]:
        """This plan's checks mapping (maps check name to :class:`Check`).

        This property is currently read-only.
        """
        return self._checks

    @property
    def log_targets(self) -> dict[str, LogTarget]:
        """This plan's log targets mapping (maps log target name to :class:`LogTarget`).

        This property is currently read-only.
        """
        return self._log_targets

    def to_dict(self) -> PlanDict:
        """Convert this plan to its dict representation."""
        fields = [
            ('services', {name: service.to_dict() for name, service in self._services.items()}),
            ('checks', {name: check.to_dict() for name, check in self._checks.items()}),
            (
                'log-targets',
                {name: target.to_dict() for name, target in self._log_targets.items()},
            ),
        ]
        dct: dict[str, Any] = {name: value for name, value in fields if value}
        dct.update(copy.deepcopy(self._unknown_fields))
        return typing.cast('PlanDict', dct)

    def to_yaml(self) -> str:
        """Return this plan's YAML representation."""
        return yaml.safe_dump(self.to_dict())

    __str__ = to_yaml

    def __repr__(self):
        return f'Plan({self.to_dict()!r})'

    def __eq__(self, other: PlanDict | Plan) -> bool:
        if isinstance(other, dict):
            return self.to_dict() == other
        elif isinstance(other, Plan):
            return self.to_dict() == other.to_dict()
        return NotImplemented


class Layer:
    """Represents a Pebble configuration layer.

    The format of this is documented at
    https://ubuntu.com/docs/pebble/reference/layer-specification/
    """

    # The fields that are modelled. Any others are kept as they are.
    _FIELDS: ClassVar[frozenset[str]] = frozenset({
        'summary',
        'description',
        'services',
        'checks',
        'log-targets',
    })

    #: Summary of the purpose of this layer.
    summary: str
    #: Long-form description of this layer.
    description: str
    #: Mapping of name to :class:`Service` defined by this layer.
    services: dict[str, Service]
    #: Mapping of check to :class:`Check` defined by this layer.
    checks: dict[str, Check]
    #: Mapping of target to :class:`LogTarget` defined by this layer.
    log_targets: dict[str, LogTarget]

    _unknown_fields: dict[str, Any]

    def __init__(self, raw: str | LayerDict | None = None):
        if isinstance(raw, str):
            loaded: Mapping[str, Any] | None = yaml.safe_load(raw)
        else:
            loaded = raw
        d = typing.cast('LayerDict', _without_nulls(loaded))

        self.summary = d.get('summary', '')
        self.description = d.get('description', '')
        self.services = {
            name: Service(name, service) for name, service in d.get('services', {}).items()
        }
        self.checks = {name: Check(name, check) for name, check in d.get('checks', {}).items()}
        self.log_targets = {
            name: LogTarget(name, target) for name, target in d.get('log-targets', {}).items()
        }
        self._unknown_fields = _get_unknown_fields(d, self._FIELDS)

    def to_yaml(self) -> str:
        """Convert this layer to its YAML representation."""
        return yaml.safe_dump(self.to_dict())

    def to_dict(self) -> LayerDict:
        """Convert this layer to its dict representation."""
        fields = [
            ('summary', self.summary),
            ('description', self.description),
            ('services', {name: service.to_dict() for name, service in self.services.items()}),
            ('checks', {name: check.to_dict() for name, check in self.checks.items()}),
            ('log-targets', {name: target.to_dict() for name, target in self.log_targets.items()}),
        ]
        dct: dict[str, Any] = {name: value for name, value in fields if value}
        dct.update(copy.deepcopy(self._unknown_fields))
        return typing.cast('LayerDict', dct)

    def __repr__(self) -> str:
        return f'Layer({self.to_dict()!r})'

    def __eq__(self, other: LayerDict | Layer) -> bool:
        """Reports whether this layer configuration is equal to another."""
        if isinstance(other, dict):
            return self.to_dict() == other
        elif isinstance(other, Layer):
            return self.to_dict() == other.to_dict()
        else:
            return NotImplemented

    __str__ = to_yaml


class Service:
    """Represents a service description in a Pebble configuration layer."""

    # The fields that are modelled. Any others are kept as they are.
    _FIELDS: ClassVar[frozenset[str]] = frozenset({
        'summary',
        'description',
        'startup',
        'override',
        'command',
        'after',
        'before',
        'requires',
        'environment',
        'user',
        'user-id',
        'group',
        'group-id',
        'working-dir',
        'on-success',
        'on-failure',
        'on-check-failure',
        'backoff-delay',
        'backoff-factor',
        'backoff-limit',
        'kill-delay',
    })

    name: str
    """Name of the service."""

    summary: str
    """Short description of the service."""

    description: str
    """Longer description of the service."""

    startup: str
    """Startup mode, ``'enabled'`` or ``'disabled'``, or an empty string if not set."""

    override: str
    """How this service combines with a service of the same name in earlier layers.

    Either ``'merge'`` or ``'replace'``, or an empty string if not set.
    """

    command: str
    """Command to run the service."""

    after: list[str]
    """Services that this service starts after."""

    before: list[str]
    """Services that this service starts before."""

    requires: list[str]
    """Services that must start along with this service."""

    environment: dict[str, str]
    """Environment variables for the service's command."""

    user: str
    """Username to run the service as."""

    user_id: int | None
    """User ID to run the service as."""

    group: str
    """Group name to run the service as."""

    group_id: int | None
    """Group ID to run the service as."""

    working_dir: str
    """Working directory for the service's command."""

    on_success: str
    """Action to take when the service exits successfully.

    For example, ``'restart'`` or ``'shutdown'``.
    """

    on_failure: str
    """Action to take when the service exits with an error.

    For example, ``'restart'`` or ``'shutdown'``.
    """

    on_check_failure: dict[str, Any]
    """Actions to take when a health check fails, keyed by check name."""

    backoff_delay: str
    """Initial delay before restarting the service, for example ``'500ms'``."""

    backoff_factor: float | None
    """Factor by which the backoff delay increases after each restart."""

    backoff_limit: str
    """Maximum backoff delay, for example ``'30s'``."""

    kill_delay: str | None
    """Time to wait after sending SIGTERM before sending SIGKILL, for example ``'5s'``."""

    _unknown_fields: dict[str, Any]

    def __init__(self, name: str, raw: ServiceDict | None = None):
        self.name = name
        dct = typing.cast('ServiceDict', _without_nulls(raw))
        self.summary = dct.get('summary', '')
        self.description = dct.get('description', '')
        self.startup = dct.get('startup', '')
        self.override = dct.get('override', '')
        self.command = dct.get('command', '')
        self.after = list(dct.get('after', []))
        self.before = list(dct.get('before', []))
        self.requires = list(dct.get('requires', []))
        self.environment = dict(dct.get('environment', {}))
        self.user = dct.get('user', '')
        self.user_id = dct.get('user-id')
        self.group = dct.get('group', '')
        self.group_id = dct.get('group-id')
        self.working_dir = dct.get('working-dir', '')
        self.on_success = dct.get('on-success', '')
        self.on_failure = dct.get('on-failure', '')
        self.on_check_failure = dict(dct.get('on-check-failure', {}))
        self.backoff_delay = dct.get('backoff-delay', '')
        self.backoff_factor = dct.get('backoff-factor')
        self.backoff_limit = dct.get('backoff-limit', '')
        self.kill_delay = dct.get('kill-delay', '')
        self._unknown_fields = _get_unknown_fields(dct, self._FIELDS)

    def to_dict(self) -> ServiceDict:
        """Convert this service object to its dict representation."""
        fields = [
            ('summary', self.summary),
            ('description', self.description),
            ('startup', self.startup),
            ('override', self.override),
            ('command', self.command),
            ('after', self.after),
            ('before', self.before),
            ('requires', self.requires),
            ('environment', self.environment),
            ('user', self.user),
            ('user-id', self.user_id),
            ('group', self.group),
            ('group-id', self.group_id),
            ('working-dir', self.working_dir),
            ('on-success', self.on_success),
            ('on-failure', self.on_failure),
            ('on-check-failure', self.on_check_failure),
            ('backoff-delay', self.backoff_delay),
            ('backoff-factor', self.backoff_factor),
            ('backoff-limit', self.backoff_limit),
            ('kill-delay', self.kill_delay),
        ]
        dct = {
            name: value
            for name, value in fields
            if value or (name in ('user-id', 'group-id') and value is not None)
        }
        dct.update(copy.deepcopy(self._unknown_fields))
        return typing.cast('ServiceDict', dct)

    def __repr__(self) -> str:
        return f'Service({self.to_dict()!r})'

    def __eq__(self, other: ServiceDict | Service) -> bool:
        """Reports whether this service configuration is equal to another."""
        if isinstance(other, dict):
            return self.to_dict() == other
        elif isinstance(other, Service):
            return self.to_dict() == other.to_dict()
        else:
            return NotImplemented


class ServiceStartup(enum.Enum):
    """Enum of service startup options."""

    ENABLED = 'enabled'
    DISABLED = 'disabled'


class ServiceStatus(enum.Enum):
    """Enum of service statuses."""

    ACTIVE = 'active'
    INACTIVE = 'inactive'
    ERROR = 'error'


class ServiceInfo:
    """Service status information."""

    name: str
    """Name of the service."""

    startup: ServiceStartup | str
    """Startup mode, or the raw string if Pebble returns an unknown value."""

    current: ServiceStatus | str
    """Current status of the service, or the raw string if Pebble returns an unknown value."""

    def __init__(
        self,
        name: str,
        startup: ServiceStartup | str,
        current: ServiceStatus | str,
    ):
        self.name = name
        self.startup = startup
        self.current = current

    def is_running(self) -> bool:
        """Return ``True`` if this service is running (in the active state)."""
        return self.current == ServiceStatus.ACTIVE

    @classmethod
    def from_dict(cls, d: _ServiceInfoDict) -> ServiceInfo:
        """Create new ServiceInfo object from dict parsed from JSON."""
        try:
            startup = ServiceStartup(d['startup'])
        except ValueError:
            startup = d['startup']
        try:
            current = ServiceStatus(d['current'])
        except ValueError:
            current = d['current']
        return cls(
            name=d['name'],
            startup=startup,
            current=current,
        )

    def __repr__(self):
        return f'ServiceInfo(name={self.name!r}, startup={self.startup}, current={self.current})'


class Check:
    """Represents a check in a Pebble configuration layer."""

    # The fields that are modelled. Any others are kept as they are.
    _FIELDS: ClassVar[frozenset[str]] = frozenset({
        'override',
        'level',
        'startup',
        'period',
        'timeout',
        'threshold',
        'http',
        'tcp',
        'exec',
    })

    name: str
    """Name of the check."""

    override: str
    """How this check combines with a check of the same name in earlier layers.

    Either ``'merge'`` or ``'replace'``, or an empty string if not set.
    """

    level: CheckLevel | str
    """Level of the check, or the raw string if the level is unknown."""

    startup: CheckStartup
    """Startup mode of the check. :attr:`CheckStartup.UNSET` is treated as enabled."""

    period: str | None
    """How often to run the check, for example ``'10s'``."""

    timeout: str | None
    """How long to wait for the check to complete before it fails, for example ``'3s'``."""

    threshold: int | None
    """Number of consecutive failures before the check is considered down."""

    http: HttpDict | None
    """Configuration for an HTTP check, or ``None`` if this isn't an HTTP check."""

    tcp: TcpDict | None
    """Configuration for a TCP check, or ``None`` if this isn't a TCP check."""

    exec: ExecDict | None
    """Configuration for an exec check, or ``None`` if this isn't an exec check."""

    _unknown_fields: dict[str, Any]

    def __init__(self, name: str, raw: CheckDict | None = None):
        self.name = name
        dct = typing.cast('CheckDict', _without_nulls(raw))
        self.override = dct.get('override', '')
        try:
            level: CheckLevel | str = CheckLevel(dct.get('level', ''))
        except ValueError:
            level = dct.get('level', '')
        self.level = level
        self.startup = CheckStartup(dct.get('startup', ''))
        self.period = dct.get('period', '')
        self.timeout = dct.get('timeout', '')
        self.threshold = dct.get('threshold')

        http = dct.get('http')
        if http is not None:
            http = copy.deepcopy(http)
        self.http = http

        tcp = dct.get('tcp')
        if tcp is not None:
            tcp = copy.deepcopy(tcp)
        self.tcp = tcp

        exec_ = dct.get('exec')
        if exec_ is not None:
            exec_ = copy.deepcopy(exec_)
        self.exec = exec_
        self._unknown_fields = _get_unknown_fields(dct, self._FIELDS)

    def to_dict(self) -> CheckDict:
        """Convert this check object to its dict representation."""
        level: str = self.level.value if isinstance(self.level, CheckLevel) else self.level
        fields = [
            ('override', self.override),
            ('level', level),
            ('startup', self.startup.value),
            ('period', self.period),
            ('timeout', self.timeout),
            ('threshold', self.threshold),
            ('http', self.http),
            ('tcp', self.tcp),
            ('exec', self.exec),
        ]
        dct: dict[str, Any] = {name: value for name, value in fields if value}
        dct.update(copy.deepcopy(self._unknown_fields))
        return typing.cast('CheckDict', dct)

    def __repr__(self) -> str:
        return f'Check({self.to_dict()!r})'

    def __eq__(self, other: CheckDict | Check) -> bool:
        """Reports whether this check configuration is equal to another."""
        if isinstance(other, dict):
            return self.to_dict() == other
        elif isinstance(other, Check):
            return self.to_dict() == other.to_dict()
        else:
            return NotImplemented


class CheckLevel(enum.Enum):
    """Enum of check levels."""

    UNSET = ''
    ALIVE = 'alive'
    READY = 'ready'


class CheckStatus(enum.Enum):
    """Enum of check statuses."""

    UP = 'up'
    DOWN = 'down'
    INACTIVE = 'inactive'


class CheckStartup(enum.Enum):
    """Enum of check startup options."""

    UNSET = ''  # Note that this is treated as ENABLED.
    ENABLED = 'enabled'
    DISABLED = 'disabled'


class LogTarget:
    """Represents a log target in a Pebble configuration layer."""

    # The fields that are modelled. Any others are kept as they are.
    _FIELDS: ClassVar[frozenset[str]] = frozenset({
        'override',
        'type',
        'location',
        'services',
        'labels',
    })

    name: str
    """Name of the log target."""

    override: str
    """How this log target combines with a log target of the same name in earlier layers.

    Either ``'merge'`` or ``'replace'``, or an empty string if not set.
    """

    type: str
    """Type of the log target, for example ``'loki'`` or ``'opentelemetry'``."""

    location: str
    """URL of the log target's endpoint."""

    services: list[str]
    """Services whose logs are forwarded to this log target.

    ``'all'`` selects all services, and a ``-`` prefix removes a service selected by
    an earlier layer.
    """

    labels: dict[str, str]
    """Labels to add to the logs sent to this log target."""

    _unknown_fields: dict[str, Any]

    def __init__(self, name: str, raw: LogTargetDict | None = None):
        self.name = name
        dct = typing.cast('LogTargetDict', _without_nulls(raw))
        self.override = dct.get('override', '')
        self.type = dct.get('type', '')
        self.location = dct.get('location', '')
        self.services = list(dct.get('services', []))
        labels = dct.get('labels')
        labels = copy.deepcopy(labels) if labels is not None else {}
        self.labels = labels
        self._unknown_fields = _get_unknown_fields(dct, self._FIELDS)

    def to_dict(self) -> LogTargetDict:
        """Convert this log target object to its dict representation."""
        fields = [
            ('override', self.override),
            ('type', self.type),
            ('location', self.location),
            ('services', self.services),
            ('labels', self.labels),
        ]
        dct: dict[str, Any] = {name: value for name, value in fields if value}
        dct.update(copy.deepcopy(self._unknown_fields))
        return typing.cast('LogTargetDict', dct)

    def __repr__(self):
        return f'LogTarget({self.to_dict()!r})'

    def __eq__(self, other: LogTargetDict | LogTarget) -> bool:
        if isinstance(other, dict):
            return self.to_dict() == other
        elif isinstance(other, LogTarget):
            return self.to_dict() == other.to_dict()
        else:
            return NotImplemented


class FileType(enum.Enum):
    """Enum of file types."""

    FILE = 'file'
    DIRECTORY = 'directory'
    SYMLINK = 'symlink'
    SOCKET = 'socket'
    NAMED_PIPE = 'named-pipe'
    DEVICE = 'device'
    UNKNOWN = 'unknown'


class FileInfo:
    """Stat-like information about a single file or directory."""

    path: str
    """Full path of the file."""

    name: str
    """Base name of the file."""

    type: FileType | str
    """Type of the file ("file", "directory", "symlink", etc)."""

    size: int | None
    """Size of the file (will be 0 if ``type`` is not "file")."""

    permissions: int
    """Unix permissions of the file."""

    last_modified: datetime.datetime
    """Time file was last modified."""

    user_id: int | None
    """User ID of the file."""

    user: str | None
    """Username of the file."""

    group_id: int | None
    """Group ID of the file."""

    group: str | None
    """Group name of the file."""

    def __init__(
        self,
        path: str,
        name: str,
        type: FileType | str,
        size: int | None,
        permissions: int,
        last_modified: datetime.datetime,
        user_id: int | None,
        user: str | None,
        group_id: int | None,
        group: str | None,
    ):
        self.path = path
        self.name = name
        self.type = type
        self.size = size
        self.permissions = permissions
        self.last_modified = last_modified
        self.user_id = user_id
        self.user = user
        self.group_id = group_id
        self.group = group

    @classmethod
    def from_dict(cls, d: _FileInfoDict) -> FileInfo:
        """Create new FileInfo object from dict parsed from JSON."""
        try:
            file_type = FileType(d['type'])
        except ValueError:
            file_type = d['type']
        return cls(
            path=d['path'],
            name=d['name'],
            type=file_type,
            size=d.get('size'),
            permissions=int(d['permissions'], 8),
            last_modified=timeconv.parse_rfc3339(d['last-modified']),
            user_id=d.get('user-id'),
            user=d.get('user'),
            group_id=d.get('group-id'),
            group=d.get('group'),
        )

    def __repr__(self):
        return (
            'FileInfo('
            f'path={self.path!r}, '
            f'name={self.name!r}, '
            f'type={self.type}, '
            f'size={self.size}, '
            f'permissions=0o{self.permissions:o}, '
            f'last_modified={self.last_modified!r}, '
            f'user_id={self.user_id}, '
            f'user={self.user!r}, '
            f'group_id={self.group_id}, '
            f'group={self.group!r})'
        )


class CheckInfo:
    """Check status information.

    A list of these objects is returned from :meth:`Client.get_checks`.
    """

    name: str
    """Name of the check."""

    level: CheckLevel | str | None
    """Check level.

    This can be :attr:`CheckLevel.ALIVE`, :attr:`CheckLevel.READY`, or
    :attr:`CheckLevel.UNSET` (level not set). A level that this version of ops
    doesn't recognise is kept as a ``str``.
    """

    startup: CheckStartup
    """Startup mode.

    :attr:`CheckStartup.ENABLED` means the check will be started when added, and
    in a replan. :attr:`CheckStartup.DISABLED` means the check must be manually
    started.
    """

    status: CheckStatus | str
    """Status of the check.

    :attr:`CheckStatus.UP` means the check is healthy (the number of failures
    is less than the threshold), :attr:`CheckStatus.DOWN` means the check is
    unhealthy (the number of failures has reached the threshold), and
    :attr:`CheckStatus.INACTIVE` means the check is not running.
    """

    successes: int | None
    """Number of times this check has succeeded.

    This will be zero if the check has never run successfully after being started,
    either on Pebble startup through `startup: enabled`, or due to
    :meth:`Client.start_checks`. It is reset to one when the check
    succeeds after the check's failure threshold was reached.

    This will be ``None`` if the version of Pebble being queried doesn't return
    the ``successes`` field (introduced in Pebble v1.23.0).
    """

    failures: int
    """Number of failures since the check last succeeded.

    This is reset to zero if the check succeeds.
    """

    threshold: int
    """Failure threshold.

    This is how many consecutive failures for the check to be considered "down".
    """

    change_id: ChangeID | None
    """Change ID of ``perform-check`` or ``recover-check`` change driving this check.

    This will be ``None`` on older versions of Pebble, which did not use changes
    to drive health checks.
    """

    def __init__(
        self,
        name: str,
        level: CheckLevel | str | None,
        status: CheckStatus | str,
        successes: int | None = None,
        failures: int = 0,
        threshold: int = 0,
        change_id: ChangeID | None = None,
        startup: CheckStartup = CheckStartup.ENABLED,
    ):
        self.name = name
        self.level = level
        self.startup = startup
        self.status = status
        self.successes = successes
        self.failures = failures
        self.threshold = threshold
        self.change_id = change_id

    @classmethod
    def from_dict(cls, d: _CheckInfoDict) -> CheckInfo:
        """Create new :class:`CheckInfo` object from dict parsed from JSON."""
        try:
            level = CheckLevel(d.get('level', ''))
        except ValueError:
            level = d.get('level')
        try:
            status = CheckStatus(d['status'])
        except ValueError:
            status = d['status']
        change_id = ChangeID(d['change-id']) if 'change-id' in d else None
        if not change_id and 'startup' in d:
            # This is a version of Pebble that supports stopping checks, which
            # means that the check is inactive if it has no change ID.
            status = CheckStatus.INACTIVE
        return cls(
            name=d['name'],
            level=level,
            startup=CheckStartup(d.get('startup', 'enabled')),
            status=status,
            successes=d.get('successes'),
            failures=d.get('failures', 0),
            threshold=d['threshold'],
            change_id=change_id,
        )

    def __repr__(self):
        return (
            'CheckInfo('
            f'name={self.name!r}, '
            f'level={self.level}, '
            f'startup={self.startup}, '
            f'status={self.status}, '
            f'successes={self.successes}, '
            f'failures={self.failures}, '
            f'threshold={self.threshold!r}, '
            f'change_id={self.change_id!r})'
        )

    @property
    def has_run(self) -> bool:
        """Report whether this check has run at least once (successfully or otherwise).

        Raises:
            NotImplementedError: If running against a version of Pebble too
                old to support the "successes" field.
        """
        if self.successes is None:
            raise NotImplementedError(
                'Pebble version doesn\'t support "successes" (introduced in Pebble 1.23.0)'
            )
        return self.successes > 0 or self.failures > 0


class NoticeType(enum.Enum):
    """Enum of notice types."""

    CUSTOM = 'custom'
    """A custom notice reported via the Pebble client API or ``pebble notify``.
    The key and data fields are provided by the user. The key must be in
    the format ``example.com/path`` to ensure well-namespaced notice keys.
    """

    CHANGE_UPDATE = 'change-update'
    """Recorded whenever a change's status is updated. The key for change-update
    notices is the change ID.
    """


class NoticesUsers(enum.Enum):
    """Enum of :meth:`Client.get_notices` ``users`` values."""

    ALL = 'all'
    """Return notices from all users (any user ID, including public notices).

    This only works for Pebble admins (for example, root).
    """


class ChangeKind(enum.Enum):
    """Enum of Pebble Change kinds."""

    START = 'start'
    STOP = 'stop'
    RESTART = 'restart'
    REPLAN = 'replan'
    EXEC = 'exec'
    RECOVER_CHECK = 'recover-check'
    PERFORM_CHECK = 'perform-check'


class ChangeStatus(enum.Enum):
    """Enum of Pebble Change statuses."""

    HOLD = 'Hold'
    """Hold status means the task should not run for the moment, perhaps as a
	consequence of an error on another task."""

    DO = 'Do'
    """Do status means the change or task is ready to start."""

    DOING = 'Doing'
    """Doing status means the change or task is running or an attempt was made to run it."""

    DONE = 'Done'
    """Done status means the change or task was accomplished successfully."""

    ABORT = 'Abort'
    """Abort status means the task should stop doing its activities and then undo."""

    UNDO = 'Undo'
    """Undo status means the change or task should be undone, probably due to an error."""

    UNDOING = 'Undoing'
    """UndoingStatus means the change or task is being undone or an attempt was made to undo it."""

    ERROR = 'Error'
    """Error status means the change or task has errored out while running or being undone."""

    WAIT = 'Wait'
    """Wait status means the task was accomplished successfully but some
	external event needs to happen before work can progress further."""


@dataclasses.dataclass(frozen=True)
class Notice:
    """Information about a single notice."""

    id: str
    """Server-generated unique ID for this notice."""

    user_id: int | None
    """UID of the user who may view this notice (None means notice is public)."""

    type: NoticeType | str
    """Type of the notice."""

    key: str
    """The notice key, a string that differentiates notices of this type.

    This is in the format ``example.com/path``.
    """

    first_occurred: datetime.datetime
    """The first time one of these notices (type and key combination) occurs."""

    last_occurred: datetime.datetime
    """The last time one of these notices occurred."""

    last_repeated: datetime.datetime
    """The time this notice was last repeated.

    See Pebble's `Notices documentation <https://ubuntu.com/docs/pebble/reference/notices/>`_
    for an explanation of what "repeated" means.
    """

    occurrences: int
    """The number of times one of these notices has occurred."""

    last_data: dict[str, str] = dataclasses.field(default_factory=dict[str, str])
    """Additional data captured from the last occurrence of one of these notices."""

    repeat_after: datetime.timedelta | None = None
    """Minimum time after one of these was last repeated before Pebble will repeat it again."""

    expire_after: datetime.timedelta | None = None
    """How long since one of these last occurred until Pebble will drop the notice."""

    @classmethod
    def from_dict(cls, d: _NoticeDict) -> Notice:
        """Create new Notice object from dict parsed from JSON."""
        try:
            notice_type = NoticeType(d['type'])
        except ValueError:
            notice_type = d['type']
        return cls(
            id=d['id'],
            user_id=d.get('user-id'),
            type=notice_type,
            key=d['key'],
            first_occurred=timeconv.parse_rfc3339(d['first-occurred']),
            last_occurred=timeconv.parse_rfc3339(d['last-occurred']),
            last_repeated=timeconv.parse_rfc3339(d['last-repeated']),
            occurrences=d['occurrences'],
            last_data=d.get('last-data') or {},
            repeat_after=timeconv.parse_duration(d['repeat-after'])
            if 'repeat-after' in d
            else None,
            expire_after=timeconv.parse_duration(d['expire-after'])
            if 'expire-after' in d
            else None,
        )


class ExecProcess(Generic[AnyStr]):
    """Represents a process started by :meth:`Client.exec`.

    To avoid deadlocks, most users should use :meth:`wait_output` instead of
    reading and writing the :attr:`stdin`, :attr:`stdout`, and :attr:`stderr`
    attributes directly. Alternatively, users can pass stdin/stdout/stderr to
    :meth:`Client.exec`.

    This class should not be instantiated directly, only via
    :meth:`Client.exec`.
    """

    stdin: IO[AnyStr] | None
    """Standard input for the process.

    If the stdin argument was not passed to :meth:`Client.exec`, this is a
    writable file-like object the caller can use to stream input to the
    process. It is ``None`` if stdin was passed to :meth:`Client.exec`.
    """

    stdout: IO[AnyStr] | None
    """Standard output from the process.

    If the stdout argument was not passed to :meth:`Client.exec`, this is a
    readable file-like object the caller can use to stream output from the
    process. It is ``None`` if stdout was passed to :meth:`Client.exec`.
    """

    stderr: IO[AnyStr] | None
    """Standard error from the process.

    If the stderr argument was not passed to :meth:`Client.exec` and
    ``combine_stderr`` was ``False``, this is a readable file-like object the
    caller can use to stream error output from the process. It is ``None`` if
    stderr was passed to :meth:`Client.exec` or ``combine_stderr`` was ``True``.
    """

    def __init__(
        self,
        stdin: IO[AnyStr] | None,
        stdout: IO[AnyStr] | None,
        stderr: IO[AnyStr] | None,
        client: Client,
        timeout: float | None,
        control_ws: _WebSocket,
        stdio_ws: _WebSocket,
        stderr_ws: _WebSocket | None,
        command: list[str],
        encoding: str | None,
        change_id: ChangeID,
        cancel_stdin: Callable[[], None] | None,
        cancel_reader: int | None,
        threads: list[threading.Thread],
        stdin_thread: threading.Thread | None = None,
        output_errors: list[Exception] | None = None,
        stdin_errors: list[Exception] | None = None,
        finished: threading.Event | None = None,
    ):
        self.stdin = stdin
        self.stdout = stdout
        self.stderr = stderr
        self._client = client
        self._timeout = timeout
        self._control_ws = control_ws
        self._stdio_ws = stdio_ws
        self._stderr_ws = stderr_ws
        self._command = command
        self._encoding = encoding
        self._change_id = change_id
        self._cancel_stdin = cancel_stdin
        self._cancel_reader = cancel_reader
        self._threads = threads
        self._stdin_thread = stdin_thread
        self._output_errors = output_errors if output_errors is not None else []
        self._stdin_errors = stdin_errors if stdin_errors is not None else []
        self._finished = finished if finished is not None else threading.Event()
        self._waited = False

    def __del__(self):
        if not self._waited:
            msg = 'ExecProcess instance garbage collected without call to wait() or wait_output()'
            warnings.warn(msg, ResourceWarning)

    def wait(self) -> None:
        """Wait for the process to finish.

        If a timeout was specified to the :meth:`Client.exec` call, this waits
        at most that duration.

        Raises:
            ChangeError: if there was an error starting or running the process.
            ExecError: if the process exits with a non-zero exit code.
            Exception: whatever reading the ``stdin`` or writing to the
                ``stdout`` or ``stderr`` passed to :meth:`Client.exec` raised.
                If reading failed, the process is killed, and its standard
                input is ended, so a process it started may act on the part of
                the input it was sent. If the process had already finished by
                itself, it didn't need that input, and the error is ignored. If
                writing failed, the process isn't stopped, and the rest of that
                output is discarded. The exception is raised once the process
                has finished, instead of :class:`ExecError`. If another
                exception is raised instead, for example :class:`ChangeError`
                or :class:`TimeoutError`, this exception is its ``__cause__``.
        """
        with self._client._start_span('pebble wait'):
            exit_code = self._wait()
            if exit_code != 0:
                raise ExecError(self._command, exit_code, None, None)

    def _wait(self) -> int:
        self._waited = True
        timeout = self._timeout
        if timeout is not None:
            # A bit more than the command timeout to ensure that happens first
            timeout += 1
        try:
            change = self._client.wait_change(self._change_id, timeout=timeout)
        except BaseException as e:
            self._finished.set()
            # The wait failed or was interrupted, for example because the
            # change didn't finish before the client-side timeout above. The
            # I/O threads may still be blocked on their websockets, so tear
            # the connections down to unblock them, and reap the threads
            # before propagating the error, otherwise they're left running
            # and at interpreter shutdown block the join of non-daemon
            # threads (#2556).
            self._teardown_after_error()
            errors = self._stdin_errors + self._output_errors
            if errors and isinstance(e, Exception) and e.__cause__ is None:
                e.__cause__ = errors[0]
            raise
        self._finished.set()

        # If stdin reader thread is running, stop it
        if self._cancel_stdin is not None:
            self._cancel_stdin()
            self._cancel_stdin = None

        # Wait for the output threads to finish (for example, message barrier sent).
        for thread in self._threads:
            if thread is not self._stdin_thread:
                thread.join()

        if self._stdin_thread is not None:
            self._join_stdin_thread()

        # If we opened a cancel_reader pipe, close the read side now (write
        # side was already closed by _cancel_stdin()). Clear it afterwards so
        # that a second call to _wait() (e.g. wait() then wait_output()) can't
        # close the same fd again, matching _teardown_after_error().
        if self._cancel_reader is not None:
            os.close(self._cancel_reader)
            self._cancel_reader = None

        # Close websockets (shutdown doesn't send CLOSE message or wait for response).
        self._control_ws.shutdown()
        self._stdio_ws.shutdown()
        if self._stderr_ws is not None:
            self._stderr_ws.shutdown()

        exit_code = -1
        if change.tasks:
            exit_code = change.tasks[0].data.get('exit-code', -1)

        # After a stdin error, the stdin thread kills the process. If the
        # process had already finished by itself, it never read the input
        # that failed, so the error doesn't matter.
        errors = self._output_errors
        if self._stdin_errors and (change.err or exit_code in _KILLED_EXIT_CODES):
            errors = self._stdin_errors + errors

        if change.err:
            if errors:
                raise ChangeError(change.err, change) from errors[0]
            raise ChangeError(change.err, change)

        if errors:
            raise errors[0]

        return exit_code

    def _join_stdin_thread(self) -> None:
        assert self._stdin_thread is not None
        # The process has exited, so any stdin not sent yet isn't wanted. If
        # the process exited without reading all of it, Pebble stops reading
        # the websocket, and once the socket buffers are full the thread is
        # blocked sending, so close the websocket to unblock it. The output
        # threads have finished by now, so no output is lost.
        if not self._stdin_thread.is_alive():
            return
        _force_close_websocket(self._stdio_ws)
        self._stdin_thread.join(timeout=1.0)
        if self._stdin_thread.is_alive():
            logger.warning('exec stdin thread did not finish after the process exited')

    def _teardown_after_error(self) -> None:
        # If stdin reader thread is running, stop it.
        if self._cancel_stdin is not None:
            self._cancel_stdin()
            self._cancel_stdin = None

        # Unlike the success path, close the websockets before joining the
        # I/O threads: the server hasn't finished the exec, so the threads
        # are still blocked reading from the websockets and would never
        # finish on their own.
        _force_close_websocket(self._control_ws)
        _force_close_websocket(self._stdio_ws)
        if self._stderr_ws is not None:
            _force_close_websocket(self._stderr_ws)

        for thread in self._threads:
            # With the websockets closed the threads exit almost immediately;
            # the timeout is belt-and-braces (they're daemon threads, so even
            # a leak here can't block interpreter shutdown).
            thread.join(timeout=1.0)
            if thread.is_alive():
                logger.warning('exec I/O thread did not finish after error in wait')

        # If we opened a cancel_reader pipe, close the read side now (write
        # side was already closed by _cancel_stdin()).
        if self._cancel_reader is not None:
            os.close(self._cancel_reader)
            self._cancel_reader = None

    def wait_output(self) -> tuple[AnyStr, AnyStr | None]:
        """Wait for the process to finish and return tuple of (stdout, stderr).

        If a timeout was specified to the :meth:`Client.exec` call, this waits
        at most that duration. If combine_stderr was ``True``, stdout will include
        the process's standard error, and stderr will be ``None``.

        Raises:
            ChangeError: if there was an error starting or running the process.
            ExecError: if the process exits with a non-zero exit code.
            TypeError: if :meth:`Client.exec` was called with the ``stdout`` argument.
            Exception: whatever reading the ``stdin`` or writing to the
                ``stderr`` passed to :meth:`Client.exec` raised. If reading
                failed, the process is killed, and its standard input is ended,
                so a process it started may act on the part of the input it was
                sent. If the process had already finished by itself, it didn't
                need that input, and the error is ignored. If writing failed,
                the process isn't stopped, and the rest of that output is
                discarded. The exception is raised once the process has
                finished, instead of :class:`ExecError`. If another exception
                is raised instead, for example :class:`ChangeError` or
                :class:`TimeoutError`, this exception is its ``__cause__``.
        """
        with self._client._start_span('pebble wait_output'):
            if self.stdout is None:
                raise TypeError(
                    "can't use wait_output() when exec was called with the stdout argument; "
                    'use wait() instead'
                )

            if self._encoding is not None:
                out = io.StringIO()
                err = io.StringIO() if self.stderr is not None else None
            else:
                out = io.BytesIO()
                err = io.BytesIO() if self.stderr is not None else None

            t = _start_thread(shutil.copyfileobj, self.stdout, out)
            self._threads.append(t)

            if self.stderr is not None:
                t = _start_thread(shutil.copyfileobj, self.stderr, err)
                self._threads.append(t)

            exit_code: int = self._wait()

            out_value = typing.cast('AnyStr', out.getvalue())
            err_value = typing.cast('AnyStr', err.getvalue()) if err is not None else None
            if exit_code != 0:
                raise ExecError[AnyStr](self._command, exit_code, out_value, err_value)

            return (out_value, err_value)

    def send_signal(self, sig: int | str) -> None:
        """Send the given signal to the running process.

        Args:
            sig: Name or number of signal to send, e.g., "SIGHUP", 1, or
                signal.SIGHUP.
        """
        with self._client._start_span('pebble send_signal') as span:
            if isinstance(sig, int):
                sig = signal.Signals(sig).name
            span.set_attribute('signal', sig)
            payload = {
                'command': 'signal',
                'signal': {'name': sig},
            }
            msg = json.dumps(payload, sort_keys=True)
            self._control_ws.send(msg)


def _has_fileno(f: Any) -> bool:
    """Return ``True`` if the file-like object has a valid fileno() method."""
    try:
        f.fileno()
        return True
    except Exception:  # ruff: ignore[blind-except]
        # Some types define a fileno method that raises io.UnsupportedOperation,
        # but just catching all exceptions here won't hurt.
        return False


def _reader_to_websocket(
    reader: _WebsocketReader,
    ws: _WebSocket,
    encoding: str,
    cancel_reader: int | None = None,
    bufsize: int = 16 * 1024,
    errors: list[Exception] | None = None,
    control_ws: _WebSocket | None = None,
    finished: threading.Event | None = None,
) -> None:
    """Read reader through to EOF and send each chunk read to the websocket.

    If reading or encoding raises and *errors* is given, the exception is
    appended to *errors*, and the process is killed through *control_ws* so
    that it doesn't act on part of its input. Once *finished* is set, or after
    a second, the end of the input is sent, so that a process it started isn't
    left waiting for more input. Without *errors*, the exception is raised.
    """
    try:
        while True:
            try:
                if cancel_reader is not None:
                    # Wait for either a read to be ready or the caller to cancel stdin.
                    # If the reader is also ready, drain it first so a cancel that
                    # arrives before this thread runs doesn't drop pending input.
                    result = select.select([cancel_reader, reader], [], [])
                    if reader not in result[0]:
                        break

                chunk = reader.read(bufsize)
                if isinstance(chunk, str):
                    chunk = chunk.encode(encoding)
            except Exception as e:
                if errors is None:
                    raise
                errors.append(e)
                if control_ws is not None:
                    _kill_after_stdin_error(control_ws)
                    # Pebble handles each websocket separately, so ending the
                    # input straight away could let the process see the end
                    # before the kill, and act on what it has.
                    if finished is not None:
                        finished.wait(_END_AFTER_KILL_TIMEOUT)
                break
            if not chunk:
                break
            ws.send_binary(chunk)

        ws.send('{"command":"end"}')  # Send "end" command as TEXT frame to signal EOF
    except (websocket.WebSocketException, OSError) as e:
        # The websocket was closed underneath us (for example,
        # because the exec failed and ExecProcess._wait tore the connection
        # down), so there's nowhere to send the rest of the input to.
        logger.debug('exec stdin forwarder stopped: %s', e)


# Pebble reports a process killed by a signal as 128 plus the signal number,
# and versions before 1.1.1 report it as -1.
_KILLED_EXIT_CODES = (128 + 9, -1)

# How long the stdin thread waits after killing the process before it ends the
# input anyway, for a process the killed one started.
_END_AFTER_KILL_TIMEOUT = 1.0


def _kill_after_stdin_error(control_ws: _WebSocket) -> None:
    # Pebble only signals the process itself, not processes it started,
    # which is why the end of the input is still sent afterwards.
    msg = json.dumps({'command': 'signal', 'signal': {'name': 'SIGKILL'}}, sort_keys=True)
    try:
        control_ws.send(msg)
    except (websocket.WebSocketException, OSError) as e:
        logger.debug('exec stdin forwarder could not kill the process: %s', e)


def _websocket_to_writer(
    ws: _WebSocket,
    writer: _WebsocketWriter,
    encoding: str | None,
    errors: list[Exception] | None = None,
) -> None:
    """Receive messages from websocket (until end signal) and write to writer.

    If writing raises, the exception is appended to *errors* and the rest of
    the output is read and discarded: Pebble doesn't finish the exec until
    all of the output has been sent.
    """
    failed = False

    def write(chunk: str | bytes) -> None:
        nonlocal failed
        if failed:
            return
        try:
            writer.write(chunk)
        except Exception as e:
            failed = True
            if errors is None:
                raise
            errors.append(e)

    # A multi-byte character may be split across two websocket messages, so the
    # messages cannot be decoded independently. This runs in a thread, so a
    # decoding error would have nowhere to go, and would lose the rest of the output.
    decoder = (
        None if encoding is None else codecs.getincrementaldecoder(encoding)(errors='replace')
    )
    while True:
        try:
            chunk = ws.recv()
        except (websocket.WebSocketException, OSError) as e:
            # The websocket was closed underneath us (for example, because
            # the exec failed and ExecProcess._wait tore the connection
            # down): treat it as end-of-stream rather than crashing the
            # thread.
            logger.debug('exec output forwarder stopped: %s', e)
            break

        if isinstance(chunk, str):
            try:
                payload = json.loads(chunk)
            except ValueError:
                # Garbage sent, try to keep going
                logger.warning('Cannot decode I/O command (invalid JSON)')
                continue
            command = payload.get('command')
            if command != 'end':
                # A command we don't recognize, keep going
                logger.warning('Invalid I/O command %r', command)
                continue
            # Received "end" command (EOF signal), stop thread
            break

        if failed:
            continue
        if decoder is not None:
            chunk = decoder.decode(chunk)
            if not chunk:
                continue
        write(chunk)
    if decoder is not None:
        tail = decoder.decode(b'', final=True)
        if tail:
            write(tail)


class _WebsocketWriter(io.BufferedIOBase):
    """A writable file-like object that sends what's written to it to a websocket."""

    def __init__(self, ws: _WebSocket):
        self.ws = ws

    def writable(self) -> bool:
        """Denote this file-like object as writable."""
        return True

    def write(self, chunk: str | bytes) -> int:
        """Write chunk to the websocket."""
        if not isinstance(chunk, bytes):
            raise TypeError(f'value to write must be bytes, not {type(chunk).__name__}')
        self.ws.send_binary(chunk)
        return len(chunk)

    def close(self) -> None:
        """Send end-of-file message to websocket.

        Idempotent and tolerant of the underlying websocket already being
        closed: ``ExecProcess._wait`` shuts the stdio websocket down before
        the writer (or the ``TextIOWrapper`` wrapping it) is finalised, so
        ``IOBase.__del__`` would otherwise surface a
        ``WebSocketConnectionClosedException`` as an "Exception ignored
        while finalizing file" warning on Python 3.13+ (see CPython
        gh-62948).
        """
        if self.closed:
            return
        try:
            self.ws.send('{"command":"end"}')
        except websocket.WebSocketConnectionClosedException:
            pass
        super().close()


class _WebsocketReader(io.BufferedIOBase):
    """A readable file-like object whose reads come from a websocket."""

    def __init__(self, ws: _WebSocket, encoding: str | None = None):
        self.ws = ws
        self.remaining = b''
        self.eof = False
        # Only used to find where complete characters end; the decoding itself
        # is done by the TextIOWrapper around this reader. It is fed every
        # message as it arrives, so it keeps the codec's state across the
        # whole stream (a UTF-16 or UTF-32 byte order mark is only at the
        # start, for example).
        self._decoder = (
            None if encoding is None else codecs.getincrementaldecoder(encoding)(errors='replace')
        )
        # How many characters the decoder has produced from bytes that a
        # read(-1) hasn't returned yet. A message can hold bytes that decode
        # to nothing (a byte order mark sent on its own), and returning only
        # those would look like end-of-file to the TextIOWrapper's caller.
        self._unreturned_chars = 0

    def readable(self) -> bool:
        """Denote this file-like object as readable."""
        return True

    def _recv(self) -> bytes | None:
        """Receive the next data message from the websocket, or None at EOF."""
        while True:
            try:
                chunk = self.ws.recv()
            except (websocket.WebSocketException, OSError) as e:
                # The websocket was closed underneath us (for example,
                # because the exec failed and ExecProcess._wait tore the
                # connection down): treat it as end-of-file. The error that
                # caused the teardown is reported by wait()/wait_output().
                logger.debug('exec output stream closed: %s', e)
                return None

            if isinstance(chunk, str):
                try:
                    payload = json.loads(chunk)
                except ValueError:
                    # Garbage sent, try to keep going
                    logger.warning('Cannot decode I/O command (invalid JSON)')
                    continue
                command = payload.get('command')
                if command != 'end':
                    # A command we don't recognize, keep going
                    logger.warning('Invalid I/O command %r', command)
                    continue
                # Received "end" command, return EOF designator
                return None

            if self._decoder is not None:
                self._unreturned_chars += len(self._decoder.decode(chunk))
            return chunk

    def _complete_length(self) -> int:
        """Return the length of the prefix of self.remaining that holds whole characters.

        The decoder holds back the bytes of a character that hasn't arrived in
        full yet, and those are always the last bytes received, so they are a
        suffix of self.remaining (or overlap it, if a sized read has already
        handed some of them out).
        """
        assert self._decoder is not None
        pending, _ = self._decoder.getstate()
        return max(0, len(self.remaining) - len(pending))

    def read(self, n: int = -1) -> str | bytes:
        """Read up to n bytes from the websocket (or one message if n<0)."""
        if self.eof and not self.remaining:
            # Calling read() multiple times after EOF should still return EOF
            return b''

        while not self.remaining:
            chunk = self._recv()
            if chunk is None:
                self.eof = True
                return b''
            self.remaining = chunk

        if n < 0:
            n = len(self.remaining)
            if self._decoder is not None:
                # A multi-byte character may be split across two messages, and
                # TextIOWrapper.read() decodes what it gets here as complete,
                # so hold back an incomplete character for the next read.
                n = self._complete_length()
                while n == 0 or not self._unreturned_chars:
                    chunk = self._recv()
                    if chunk is None:
                        # Hand back what there is, for the TextIOWrapper to replace.
                        self.eof = True
                        n = len(self.remaining)
                        break
                    self.remaining += chunk
                    n = self._complete_length()
                self._unreturned_chars = 0
        result: str | bytes = self.remaining[:n]
        self.remaining = self.remaining[n:]
        return result

    def read1(self, n: int = -1) -> str | bytes:
        """An alias for read.

        TextIOWrapper calls this with a size (for readline() and iteration),
        so it never reaches read()'s hold-back of a partial character. That
        is fine: on that path the wrapper's own decoder carries a partial
        character over to the next chunk. The hold-back is only for read(-1),
        which TextIOWrapper.read() decodes as if it were final.
        """
        return self.read(n)


class IdentityAccess(str, enum.Enum):
    """Enum of identity access levels."""

    # NOTE: ensure <IdentityAccessLiterals> are kept up to date in all locations
    ADMIN = 'admin'
    READ = 'read'
    METRICS = 'metrics'
    UNTRUSTED = 'untrusted'

    def __str__(self) -> str:
        """Return the string value of the enum member as if it were really just a string.

        This aligns the behaviour of (str, enum.Enum) with Python 3.11's StrEnum.
        For example: str(IdentityAccess.ADMIN) -> 'admin'
        """
        return str.__str__(self)


@dataclasses.dataclass
class LocalIdentity:
    """Local identity configuration (for Unix socket / UID authentication)."""

    user_id: int

    @classmethod
    def from_dict(cls, d: LocalIdentityDict) -> LocalIdentity:
        """Create new LocalIdentity from dict parsed from JSON."""
        return cls(user_id=d['user-id'])

    def to_dict(self) -> LocalIdentityDict:
        """Convert this local identity to its dict representation."""
        return {'user-id': self.user_id}


@dataclasses.dataclass
class BasicIdentity:
    """Basic identity configuration (for HTTP basic authentication)."""

    password: str
    """sha512-crypt-hashed password.

    When writing, this is a SHA512-crypt hashed password. When reading, it is
    returned as ``*****``.

    Use ``openssl passwd -6`` to generate a hashed password (sha512-crypt format).
    """

    @classmethod
    def from_dict(cls, d: BasicIdentityDict) -> BasicIdentity:
        """Create new BasicIdentity from dict parsed from JSON."""
        return cls(password=d['password'])

    def to_dict(self) -> BasicIdentityDict:
        """Convert this basic identity to its dict representation."""
        return {'password': self.password}

    def __str__(self) -> str:
        return f"{self.__class__.__name__}(password='*****')"


@dataclasses.dataclass
class Identity:
    """Pebble identity configuration."""

    # NOTE: ensure <IdentityAccessLiterals> are kept up to date in all locations
    access: IdentityAccess | Literal['untrusted', 'metrics', 'read', 'admin']
    local: LocalIdentity | None = None
    basic: BasicIdentity | None = None

    def __post_init__(self) -> None:
        """Validate that at least one of local or basic is provided."""
        if self.local is None and self.basic is None:
            raise ValueError('at least one of "local" or "basic" must be provided')

    @classmethod
    def from_dict(cls, d: IdentityDict) -> Identity:
        """Create new Identity from dict parsed from JSON."""
        try:
            access = IdentityAccess(d['access'])
        except ValueError:
            # An unknown 'access' value, perhaps from a newer Pebble version
            # We silently preserve it for roundtrip safety
            access = d['access']
        local = LocalIdentity.from_dict(d['local']) if 'local' in d else None
        basic = BasicIdentity.from_dict(d['basic']) if 'basic' in d else None
        return cls(access=access, local=local, basic=basic)

    def to_dict(self) -> IdentityDict:
        """Convert this identity to its dict representation."""
        result: IdentityDict = {
            'access': str(self.access)  # pyright: ignore[reportAssignmentType]
        }
        if self.local is not None:
            result['local'] = self.local.to_dict()
        if self.basic is not None:
            result['basic'] = self.basic.to_dict()
        return result


class Client:
    """Pebble API client.

    Defaults to using a Unix socket at socket_path (which must be specified
    unless a custom opener is provided).

    For methods that wait for changes, such as :meth:`start_services` and :meth:`replan_services`,
    if the change fails or times out, then a :class:`ChangeError` or :class:`TimeoutError` will be
    raised.

    All methods may raise exceptions when there are problems communicating with Pebble. Problems
    connecting to or transferring data with Pebble will raise a :class:`ConnectionError`. When an
    error occurs executing the request, such as trying to add an invalid layer or execute a command
    that does not exist, an :class:`APIError` is raised.

    The ``timeout`` parameter specifies a timeout in seconds for blocking operations like the
    connection attempt to Pebble; used by ``urllib.request.OpenerDirector.open``. It's not for
    methods like :meth:`start_services` and :meth:`replan_services` mentioned above, and it's not
    for the command execution timeout defined in method :meth:`Client.exec`.

    ``socket_path`` is available as the ``pebble.socket_path`` attribute in every tracing span
    emitted by the client. This is useful for distinguishing spans where multiple Pebble daemons
    are used.
    """

    _chunk_size = 8192

    socket_path: str
    """Path to the Pebble API Unix socket."""

    opener: urllib.request.OpenerDirector
    """Opener used to send HTTP requests to Pebble."""

    base_url: str
    """Base URL for requests to the Pebble API."""

    timeout: float
    """Timeout in seconds for blocking operations, such as connecting to Pebble."""

    def __init__(
        self,
        socket_path: str,
        opener: urllib.request.OpenerDirector | None = None,
        base_url: str = 'http://localhost',
        timeout: float = 5.0,
    ):
        if not isinstance(socket_path, str):
            raise TypeError(f'`socket_path` should be a string, not: {type(socket_path)}')
        if opener is None:
            opener = self._get_default_opener(socket_path)
        self.socket_path = socket_path
        self.opener = opener
        self.base_url = base_url
        self.timeout = timeout

    @contextlib.contextmanager
    def _start_span(self, span_name: str) -> Generator[Any]:
        """Start a tracing span, annotated with the Pebble socket path."""
        with tracer.start_as_current_span(span_name) as span:
            span.set_attribute('pebble.socket_path', self.socket_path)
            yield span

    @classmethod
    def _get_default_opener(cls, socket_path: str) -> urllib.request.OpenerDirector:
        """Build the default opener to use for requests (HTTP over Unix socket)."""
        opener = urllib.request.OpenerDirector()
        opener.add_handler(_UnixSocketHandler(socket_path))
        opener.add_handler(urllib.request.HTTPDefaultErrorHandler())
        opener.add_handler(urllib.request.HTTPRedirectHandler())
        opener.add_handler(urllib.request.HTTPErrorProcessor())
        return opener

    # we need to cast the return type depending on the request params
    def _request(
        self,
        method: str,
        path: str,
        query: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Make a JSON request to the Pebble server with the given HTTP method and path.

        If query dict is provided, it is encoded and appended as a query string
        to the URL. If body dict is provided, it is serialied as JSON and used
        as the HTTP body (with Content-Type: "application/json"). The resulting
        body is decoded from JSON.
        """
        headers = {'Accept': 'application/json'}
        data = None
        if body is not None:
            data = json.dumps(body).encode('utf-8')
            headers['Content-Type'] = 'application/json'

        response = self._request_raw(method, path, query, headers, data)
        self._ensure_content_type(response.headers, 'application/json')
        raw_resp: dict[str, Any] = json.loads(self._read_response(response))
        return raw_resp

    @staticmethod
    def _ensure_content_type(
        headers: email.message.Message,
        expected: Literal['multipart/form-data', 'application/json'],
    ) -> dict[str, str]:
        """Parse Content-Type header from headers and ensure it's equal to expected.

        Return a dict of any options in the header, e.g., {'boundary': ...}.
        """
        ctype = headers.get_content_type()
        params = headers.get_params() or []
        options = {key: value for key, value in params if value}
        if ctype != expected:
            raise ProtocolError(f'expected Content-Type {expected!r}, got {ctype!r}')
        return options

    def _request_raw(
        self,
        method: str,
        path: str,
        query: dict[str, Any] | None = None,
        headers: dict[str, Any] | None = None,
        data: bytes | Generator[bytes, Any, Any] | None = None,
    ) -> http.client.HTTPResponse:
        """Make a request to the Pebble server; return the raw HTTPResponse object."""
        url = self.base_url + path
        if query:
            url = f'{url}?{urllib.parse.urlencode(query, doseq=True)}'

        if headers is None:
            headers = {}
        request = urllib.request.Request(url, method=method, data=data, headers=headers)  # ruff: ignore[suspicious-url-open-usage]

        try:
            response = self.opener.open(request, timeout=self.timeout)
        except urllib.error.HTTPError as e:
            with e:  # close the underlying tempfile so it doesn't leak
                code = e.code
                status = e.reason
                body: dict[str, Any]
                try:
                    body = json.loads(e.read())
                    message: str = body['result']['message']
                except (OSError, ValueError, KeyError) as e2:
                    # Will only happen on read error or if Pebble sends invalid JSON.
                    body = {}
                    message = f'{type(e2).__name__} - {e2}'
            raise APIError(body, code, status, message) from None
        except urllib.error.URLError as e:
            if e.args and isinstance(e.args[0], FileNotFoundError):
                raise ConnectionError(
                    f'Could not connect to Pebble: socket not found at {self.socket_path!r} '
                    '(container restarted?)'
                ) from None
            raise ConnectionError(e.reason) from e
        except (OSError, http.client.HTTPException) as e:
            # urllib only wraps errors from sending the request. Errors while
            # waiting for the response, such as Pebble closing the connection,
            # a timeout, or something other than Pebble answering on the socket,
            # come through unwrapped. InvalidURL is the exception: building the
            # request raises that for a bad URL, so it isn't a connection error.
            if isinstance(e, http.client.InvalidURL):
                raise
            raise _wrap_response_error(e) from e

        return response

    @staticmethod
    def _read_response(response: http.client.HTTPResponse, n: int | None = None) -> bytes:
        """Read from a response, raising ConnectionError if the read fails."""
        try:
            return response.read(n)
        except (OSError, http.client.HTTPException) as e:
            raise _wrap_response_error(e) from e

    def get_system_info(self) -> SystemInfo:
        """Get system info."""
        with self._start_span('pebble get_system_info'):
            resp = self._request('GET', '/v1/system-info')
            return SystemInfo.from_dict(resp['result'])

    def get_warnings(self, select: WarningState = WarningState.PENDING) -> list[Warning]:
        """Get list of warnings in given state (pending or all)."""
        with self._start_span('pebble get_warnings') as span:
            query = {'select': select.value}
            span.set_attributes(query)
            resp = self._request('GET', '/v1/warnings', query)
            return [Warning.from_dict(w) for w in resp['result']]

    def ack_warnings(self, timestamp: datetime.datetime) -> int:
        """Acknowledge warnings up to given timestamp, return number acknowledged."""
        with self._start_span('pebble ack_warnings'):
            body = {'action': 'okay', 'timestamp': timestamp.isoformat()}
            resp = self._request('POST', '/v1/warnings', body=body)
            return resp['result']

    def get_changes(
        self,
        select: ChangeState = ChangeState.IN_PROGRESS,
        service: str | None = None,
    ) -> list[Change]:
        """Get list of changes in given state, filter by service name if given."""
        with self._start_span('pebble get_changes') as span:
            query: dict[str, str | int] = {'select': select.value}
            if service is not None:
                query['for'] = service
            span.set_attributes(query)
            resp = self._request('GET', '/v1/changes', query)
            return [Change.from_dict(c) for c in resp['result']]

    def get_change(self, change_id: ChangeID) -> Change:
        """Get single change by ID."""
        with self._start_span('pebble get_change'):
            resp = self._request('GET', f'/v1/changes/{change_id}')
            return Change.from_dict(resp['result'])

    def abort_change(self, change_id: ChangeID) -> Change:
        """Abort change with given ID."""
        with self._start_span('pebble abort_change'):
            body = {'action': 'abort'}
            resp = self._request('POST', f'/v1/changes/{change_id}', body=body)
            return Change.from_dict(resp['result'])

    def autostart_services(self, timeout: float = 30.0, delay: float = 0.1) -> ChangeID:
        """Start the startup-enabled services and wait (poll) for them to be started.

        Args:
            timeout: Seconds before autostart change is considered timed out (float). If
                timeout is 0, submit the action but don't wait; just return the change ID
                immediately.
            delay: Seconds before executing the autostart change (float).

        Returns:
            ChangeID of the autostart change.

        Raises:
            ChangeError: if one or more of the services didn't start, and ``timeout`` is non-zero.
        """
        return self._services_action('autostart', [], timeout, delay)

    def replan_services(self, timeout: float = 30.0, delay: float = 0.1) -> ChangeID:
        """Replan by (re)starting changed and startup-enabled services and checks.

        After requesting the replan, also wait for any impacted services to start.

        Args:
            timeout: Seconds before replan change is considered timed out (float). If
                timeout is 0, submit the action but don't wait; just return the change
                ID immediately.
            delay: Seconds before executing the replan change (float).

        Returns:
            ChangeID of the replan change.

        Raises:
            ChangeError: if one or more of the services didn't stop/start, and ``timeout`` is
                non-zero.
        """
        return self._services_action('replan', [], timeout, delay)

    def start_services(
        self,
        services: Iterable[str],
        timeout: float = 30.0,
        delay: float = 0.1,
    ) -> ChangeID:
        """Start services by name and wait (poll) for them to be started.

        Args:
            services: Non-empty list of services to start.
            timeout: Seconds before start change is considered timed out (float). If
                timeout is 0, submit the action but don't wait; just return the change
                ID immediately.
            delay: Seconds before executing the start change (float).

        Returns:
            ChangeID of the start change.

        Raises:
            ChangeError: if one or more of the services didn't stop/start, and ``timeout`` is
                non-zero.
        """
        return self._services_action('start', services, timeout, delay)

    def stop_services(
        self,
        services: Iterable[str],
        timeout: float = 30.0,
        delay: float = 0.1,
    ) -> ChangeID:
        """Stop services by name and wait (poll) for them to be stopped.

        Args:
            services: Non-empty list of services to stop.
            timeout: Seconds before stop change is considered timed out (float). If
                timeout is 0, submit the action but don't wait; just return the change
                ID immediately.
            delay: Seconds before executing the stop change (float).

        Returns:
            ChangeID of the stop change.

        Raises:
            ChangeError: if one or more of the services didn't stop/start and ``timeout`` is
                non-zero.
        """
        return self._services_action('stop', services, timeout, delay)

    def restart_services(
        self,
        services: Iterable[str],
        timeout: float = 30.0,
        delay: float = 0.1,
    ) -> ChangeID:
        """Restart services by name and wait (poll) for them to be started.

        Listed running services will be stopped and restarted, and listed stopped
        services will be started.

        Args:
            services: Non-empty list of services to restart.
            timeout: Seconds before restart change is considered timed out (float). If
                timeout is 0, submit the action but don't wait; just return the change
                ID immediately.
            delay: Seconds before executing the restart change (float).

        Returns:
            ChangeID of the restart change.

        Raises:
            ChangeError: if one or more of the services didn't stop/start and ``timeout`` is
                non-zero.
        """
        return self._services_action('restart', services, timeout, delay)

    def _services_action(
        self,
        action: str,
        services: Iterable[str],
        timeout: float | None,
        delay: float,
    ) -> ChangeID:
        with self._start_span(f'pebble {action}_services') as span:
            if isinstance(services, (str, bytes)) or not hasattr(services, '__iter__'):
                raise TypeError(
                    f'services must be of type Iterable[str], not {type(services).__name__}'
                )

            services = list(services)
            for s in services:
                if not isinstance(s, str):
                    raise TypeError(f'service names must be str, not {type(s).__name__}')

            body = {'action': action, 'services': services}
            span.set_attributes(body)
            resp = self._request('POST', '/v1/services', body=body)
            change_id = ChangeID(resp['change'])
            if timeout:
                change = self.wait_change(change_id, timeout=timeout, delay=delay)
                if change.err:
                    raise ChangeError(change.err, change)
            return change_id

    def wait_change(
        self,
        change_id: ChangeID,
        timeout: float | None = 30.0,
        delay: float = 0.1,
    ) -> Change:
        """Wait for the given change to be ready.

        If the Pebble server supports the /v1/changes/{id}/wait API endpoint,
        use that to avoid polling, otherwise poll /v1/changes/{id} every delay
        seconds.

        Args:
            change_id: Change ID of change to wait for.
            timeout: Maximum time in seconds to wait for the change to be
                ready. It may be ``None``, in which case wait_change never times out.
            delay: If polling, this is the delay in seconds between attempts.

        Returns:
            The Change object being waited on.

        Raises:
            TimeoutError: If the maximum timeout is reached.
        """
        with self._start_span('pebble wait_change'):
            try:
                return self._wait_change_using_wait(change_id, timeout)
            except NotImplementedError:
                # Pebble server doesn't support wait endpoint, fall back to polling
                return self._wait_change_using_polling(change_id, timeout, delay)

    def _wait_change_using_wait(self, change_id: ChangeID, timeout: float | None) -> Change:
        """Wait for a change to be ready using the wait-change API."""
        deadline = time.time() + timeout if timeout is not None else 0

        # Hit the wait endpoint every Client.timeout-1 seconds to avoid long
        # requests (the -1 is to ensure it wakes up before the socket timeout)
        while True:
            this_timeout = max(self.timeout - 1, 1)  # minimum of 1 second
            if timeout is not None:
                time_remaining = deadline - time.time()
                if time_remaining <= 0:
                    break
                # Wait the lesser of the time remaining and Client.timeout-1
                this_timeout = min(time_remaining, this_timeout)

            try:
                return self._wait_change(change_id, this_timeout)
            except builtins.TimeoutError:
                # Catch timeout from wait endpoint and loop to check deadline.
                pass

        raise TimeoutError(f'timed out waiting for change {change_id} ({timeout} seconds)')

    def _wait_change(self, change_id: ChangeID, timeout: float | None = None) -> Change:
        """Call the wait-change API endpoint directly."""
        query: dict[str, Any] = {}
        if timeout is not None:
            query['timeout'] = _format_timeout(timeout)

        try:
            resp = self._request('GET', f'/v1/changes/{change_id}/wait', query)
        except APIError as e:
            if e.code == 404:
                raise NotImplementedError(
                    'server does not implement wait-change endpoint'
                ) from None
            if e.code == 504:
                raise TimeoutError(
                    f'timed out waiting for change {change_id} ({timeout} seconds)'
                ) from None
            raise

        return Change.from_dict(resp['result'])

    def _wait_change_using_polling(
        self, change_id: ChangeID, timeout: float | None, delay: float
    ) -> Change:
        """Wait for a change to be ready by polling the get-change API."""
        deadline = time.time() + timeout if timeout is not None else 0

        while timeout is None or time.time() < deadline:
            change = self.get_change(change_id)
            if change.ready:
                return change

            time.sleep(delay)

        raise TimeoutError(f'timed out waiting for change {change_id} ({timeout} seconds)')

    def _checks_action(self, action: str, checks: Iterable[str]) -> list[str]:
        with self._start_span(f'pebble {action}_checks') as span:
            if isinstance(checks, str) or not hasattr(checks, '__iter__'):
                raise TypeError(
                    f'checks must be of type Iterable[str], not {type(checks).__name__}',
                )

            checks = tuple(checks)
            for chk in checks:
                if not isinstance(chk, str):
                    raise TypeError(f'check names must be str, not {type(chk).__name__}')

            span.set_attribute('checks', checks)
            body = {'action': action, 'checks': checks}
            resp = self._request('POST', '/v1/checks', body=body)
            # Pebble may return `changed: null` if nothing has been stopped or started.
            # Remove this crutch when Jujus that include affected Pebble have reached EOL.
            # https://github.com/canonical/pebble/issues/788
            return resp['result']['changed'] or []

    def add_layer(
        self, label: str, layer: str | LayerDict | Layer, *, combine: bool = False
    ) -> None:
        """Dynamically add a new layer onto the Pebble configuration layers.

        If combine is false (the default), append the new layer as the top
        layer with the given label. If combine is true and the label already
        exists, the two layers are combined into a single one considering the
        layer override rules; if the layer doesn't exist, it is added as usual.
        """
        with self._start_span('pebble add_layer') as span:
            if not isinstance(label, str):
                raise TypeError(f'label must be a str, not {type(label).__name__}')
            span.set_attribute('label', label)
            span.set_attribute('combine', combine)

            if isinstance(layer, str):
                layer_yaml = layer
            elif isinstance(layer, dict):
                layer_yaml = Layer(layer).to_yaml()
            elif isinstance(layer, Layer):
                layer_yaml = layer.to_yaml()
            else:
                raise TypeError(
                    f'layer must be str, dict, or pebble.Layer, not {type(layer).__name__}'
                )

            body = {
                'action': 'add',
                'combine': combine,
                'label': label,
                'format': 'yaml',
                'layer': layer_yaml,
            }
            self._request('POST', '/v1/layers', body=body)

    def get_plan(self) -> Plan:
        """Get the Pebble plan (contains combined layer configuration)."""
        with self._start_span('pebble get_plan'):
            resp = self._request('GET', '/v1/plan', {'format': 'yaml'})
            return Plan(resp['result'])

    def get_services(self, names: Iterable[str] | None = None) -> list[ServiceInfo]:
        """Get the service status for the configured services.

        If names is specified and non-empty, only fetch the service status for
        the services named.
        """
        with self._start_span('pebble get_services') as span:
            query = None
            if names is not None:
                names = list(names)
                query = {'names': ','.join(names)}
                span.set_attribute('names', names)
            resp = self._request('GET', '/v1/services', query)
            return [ServiceInfo.from_dict(info) for info in resp['result']]

    @typing.overload
    def pull(self, path: str | pathlib.PurePath, *, encoding: None) -> BinaryIO: ...

    @typing.overload
    def pull(self, path: str | pathlib.PurePath, *, encoding: str = 'utf-8') -> TextIO: ...

    def pull(
        self, path: str | pathlib.PurePath, *, encoding: str | None = 'utf-8'
    ) -> BinaryIO | TextIO:
        """Read a file's content from the remote system.

        Use the returned object as a context manager, otherwise ``close()``
        must be called manually to avoid memory leaks.

        Args:
            path: Path of the file to read from the remote system.
            encoding: Encoding to use for decoding the file's bytes to str,
                or ``None`` to specify no decoding.

        Returns:
            A readable file-like object, whose read() method will return str
            objects decoded according to the specified encoding, or bytes if
            encoding is ``None``. Use as a context manager, or call ``close()`` when done.

        Raises:
            PathError: If there was an error reading the file at path, for
                example, if the file doesn't exist or is a directory.
        """
        path = str(path)
        with self._start_span('pebble pull') as span:
            query = {
                'action': 'read',
                'path': path,
            }
            span.set_attribute('path', path)
            headers = {'Accept': 'multipart/form-data'}
            response = self._request_raw('GET', '/v1/files', query, headers)

            options = self._ensure_content_type(response.headers, 'multipart/form-data')
            boundary = options.get('boundary', '')
            if not boundary:
                raise ProtocolError(f'invalid boundary {boundary!r}')

            parser = _FilesParser(boundary)
            try:
                while True:
                    chunk = self._read_response(response, self._chunk_size)
                    if not chunk:
                        break
                    parser.feed(chunk)

                resp = parser.get_response()
                if resp is None:
                    raise ProtocolError('no "response" field in multipart body')
                self._raise_on_path_error(resp, path)

                filenames = parser.filenames()
                if not filenames:
                    raise ProtocolError('no file content in multipart response')
                elif len(filenames) > 1:
                    raise ProtocolError('single file request resulted in a multi-file response')

                filename = filenames[0]
                if filename != path:
                    raise ProtocolError(f'path not expected: {filename!r}')
                return parser.get_file(path, encoding)
            finally:
                parser.remove_files()

    @staticmethod
    def _raise_on_path_error(resp: _FilesResponse, path: str) -> None:
        result = resp['result'] or []  # in case it's null instead of []
        paths = {item['path']: item for item in result}
        if path not in paths:
            raise ProtocolError(f'path not found in response metadata: {resp}')
        error = paths[path].get('error')
        if error:
            raise PathError(error['kind'], error['message'])

    def push(
        self,
        path: str | pathlib.PurePath,
        source: _IOSource,
        *,
        encoding: str = 'utf-8',
        make_dirs: bool = False,
        permissions: int | None = None,
        user_id: int | None = None,
        user: str | None = None,
        group_id: int | None = None,
        group: str | None = None,
    ) -> None:
        """Write content to a given file path on the remote system.

        Args:
            path: Path of the file to write to on the remote system.
            source: Source of data to write. This is either a concrete str or
                bytes instance, or a readable file-like object.
            encoding: Encoding to use for encoding source str to bytes, or
                strings read from source if it is a TextIO type. Ignored if
                source is bytes or BinaryIO.
            make_dirs: If true, create parent directories if they don't exist.
            permissions: Permissions (mode) to create file with (Pebble default
                is 0o644).
            user_id: User ID (UID) for file. If neither ``group_id`` nor ``group`` is provided,
                the group is set to the user's default group.
            user: Username for file. User's UID must match ``user_id`` if both are
                specified. If neither ``group_id`` nor ``group`` is provided,
                the group is set to the user's default group.
            group_id: Group ID (GID) for file. May only be specified with ``user_id`` or ``user``.
            group: Group name for file. Group's GID must match ``group_id`` if
                both are specified. May only be specified with ``user_id`` or ``user``.

        Raises:
            PathError: If there was an error writing the file to the path; for example, if the
                destination path doesn't exist and ``make_dirs`` is not used.
            ValueError: If the path contains a carriage return, line feed, or null
                character, which can't be sent to Pebble.
        """
        path = str(path)
        # These would end the filename early in the multipart header, and Pebble
        # would reject the request with an error that doesn't mention the path.
        if any(c in path for c in '\r\n\x00'):
            raise ValueError(f'cannot push to a path containing CR, LF, or NUL: {path!r}')
        with self._start_span('pebble push') as span:
            info = self._make_auth_dict(permissions, user_id, user, group_id, group)
            info['path'] = path
            if make_dirs:
                info['make-dirs'] = True
            span.set_attributes(info)
            metadata = {
                'action': 'write',
                'files': [info],
            }

            data, content_type = self._encode_multipart(metadata, path, source, encoding)

            headers = {
                'Accept': 'application/json',
                'Content-Type': content_type,
            }
            response = self._request_raw('POST', '/v1/files', None, headers, data)
            self._ensure_content_type(response.headers, 'application/json')
            resp = json.loads(self._read_response(response))
            # we need to cast the Dict[Any, Any] to _FilesResponse
            self._raise_on_path_error(typing.cast('_FilesResponse', resp), path)

    @staticmethod
    def _make_auth_dict(
        permissions: int | None,
        user_id: int | None,
        user: str | None,
        group_id: int | None,
        group: str | None,
    ) -> _AuthDict:
        d: _AuthDict = {}
        if permissions is not None:
            d['permissions'] = format(permissions, '03o')
        if user_id is not None:
            d['user-id'] = user_id
        if user is not None:
            d['user'] = user
        if group_id is not None:
            d['group-id'] = group_id
        if group is not None:
            d['group'] = group
        return d

    def _encode_multipart(
        self, metadata: dict[str, Any], path: str, source: _IOSource, encoding: str
    ) -> tuple[Generator[bytes], str]:
        # Python's stdlib mime/multipart handling is screwy and doesn't handle
        # binary properly, so roll our own.
        source_io: _AnyStrFileLikeIO
        if isinstance(source, str):
            source_io = io.StringIO(source)
        elif isinstance(source, bytes):
            source_io = io.BytesIO(source)
        else:
            source_io = source
        boundary = binascii.hexlify(os.urandom(16))
        # Pebble reads this with Go's mime.ParseMediaType, where a backslash
        # escapes the next character if it's a tspecial. Escape \ and " as Go's
        # multipart.Writer does. It also percent-encodes CR and LF, which can't
        # be undone, so push() refuses those instead.
        path_escaped = path.replace('\\', '\\\\').replace('"', '\\"').encode('utf-8')
        content_type = f'multipart/form-data; boundary="{boundary.decode("utf-8")}"'

        def generator() -> Generator[bytes]:
            yield b''.join([
                b'--',
                boundary,
                b'\r\n',
                b'Content-Type: application/json\r\n',
                b'Content-Disposition: form-data; name="request"\r\n',
                b'\r\n',
                json.dumps(metadata).encode('utf-8'),
                b'\r\n',
                b'--',
                boundary,
                b'\r\n',
                b'Content-Type: application/octet-stream\r\n',
                b'Content-Disposition: form-data; name="files"; filename="',
                path_escaped,
                b'"\r\n',
                b'\r\n',
            ])

            content: str | bytes = source_io.read(self._chunk_size)
            while content:
                if isinstance(content, str):
                    content = content.encode(encoding)
                yield content
                content = source_io.read(self._chunk_size)

            yield b''.join([
                b'\r\n',
                b'--',
                boundary,
                b'--\r\n',
            ])

        return generator(), content_type

    def list_files(
        self, path: str | pathlib.PurePath, *, pattern: str | None = None, itself: bool = False
    ) -> list[FileInfo]:
        """Return list of directory entries from given path on remote system.

        Despite the name, this method returns a list of files *and*
        directories, similar to :func:`os.listdir` or :func:`os.scandir`.

        Args:
            path: Path of the directory to list, or path of the file to return
                information about.
            pattern: If specified, filter the list to just the files that match,
                for example ``*.txt``.
            itself: If path refers to a directory, return information about the
                directory itself, rather than its contents.

        Raises:
            PathError: if there was an error listing the directory; for example, if the directory
                does not exist.
        """
        path = str(path)
        with self._start_span('pebble list_files') as span:
            query = {'path': path}
            if pattern:
                query['pattern'] = pattern
            if itself:
                query['itself'] = 'true'
            span.set_attributes(query)
            query['action'] = 'list'
            resp = self._request('GET', '/v1/files', query)
            result: list[_FileInfoDict] = resp['result'] or []  # in case it's null instead of []
            return [FileInfo.from_dict(d) for d in result]

    def make_dir(
        self,
        path: str | pathlib.PurePath,
        *,
        make_parents: bool = False,
        permissions: int | None = None,
        user_id: int | None = None,
        user: str | None = None,
        group_id: int | None = None,
        group: str | None = None,
    ) -> None:
        """Create a directory on the remote system with the given attributes.

        Args:
            path: Path of the directory to create on the remote system.
            make_parents: If true, create parent directories if they don't exist.
            permissions: Permissions (mode) to create directory with (Pebble
                default is 0o755).
            user_id: User ID (UID) for directory. If neither ``group_id`` nor ``group``
                is provided, the group is set to the user's default group.
            user: Username for directory. User's UID must match ``user_id`` if
                both are specified. If neither ``group_id`` nor ``group`` is provided,
                the group is set to the user's default group.
            group_id: Group ID (GID) for directory.
                May only be specified with ``user_id`` or ``user``.
            group: Group name for directory. Group's GID must match ``group_id``
                if both are specified. May only be specified with ``user_id`` or ``user``.

        Raises:
            PathError: if there was an error making the directory; for example, if the parent path
                does not exist, and ``make_parents`` is not used.
        """
        path = str(path)
        with self._start_span('pebble make_dir') as span:
            info = self._make_auth_dict(permissions, user_id, user, group_id, group)
            info['path'] = path
            if make_parents:
                info['make-parents'] = True
            span.set_attributes(info)
            body = {
                'action': 'make-dirs',
                'dirs': [info],
            }
            resp = self._request('POST', '/v1/files', None, body)
            self._raise_on_path_error(typing.cast('_FilesResponse', resp), path)

    def remove_path(self, path: str | pathlib.PurePath, *, recursive: bool = False) -> None:
        """Remove a file or directory on the remote system.

        Args:
            path: Path of the file or directory to delete from the remote system.
            recursive: If true, and path is a directory, recursively delete it and
                       everything under it. If path is a file, delete the file. In
                       either case, do nothing if the file or directory does not
                       exist. Behaviourally similar to ``rm -rf <file|dir>``.

        Raises:
            pebble.PathError: If a relative path is provided, or if ``recursive`` is ``False``
                and the file or directory cannot be removed (it does not exist or is not empty).
        """
        path = str(path)
        with self._start_span('pebble remove_path') as span:
            info: dict[str, Any] = {'path': path}
            if recursive:
                info['recursive'] = True
            span.set_attributes(info)
            body = {
                'action': 'remove',
                'paths': [info],
            }
            resp = self._request('POST', '/v1/files', None, body)
            self._raise_on_path_error(typing.cast('_FilesResponse', resp), path)

    # Exec I/O is str if encoding is provided (the default)
    @typing.overload
    def exec(
        self,
        command: list[str],
        *,
        service_context: str | None = None,
        environment: dict[str, str] | None = None,
        working_dir: str | pathlib.PurePath | None = None,
        timeout: float | None = None,
        user_id: int | None = None,
        user: str | None = None,
        group_id: int | None = None,
        group: str | None = None,
        stdin: str | TextIO | None = None,
        stdout: TextIO | None = None,
        stderr: TextIO | None = None,
        encoding: str = 'utf-8',
        combine_stderr: bool = False,
    ) -> ExecProcess[str]: ...

    # Exec I/O is bytes if encoding is explicitly set to None
    @typing.overload
    def exec(
        self,
        command: list[str],
        *,
        service_context: str | None = None,
        environment: dict[str, str] | None = None,
        working_dir: str | pathlib.PurePath | None = None,
        timeout: float | None = None,
        user_id: int | None = None,
        user: str | None = None,
        group_id: int | None = None,
        group: str | None = None,
        stdin: bytes | BinaryIO | None = None,
        stdout: BinaryIO | None = None,
        stderr: BinaryIO | None = None,
        encoding: None,
        combine_stderr: bool = False,
    ) -> ExecProcess[bytes]: ...

    def exec(
        self,
        command: list[str],
        *,
        service_context: str | None = None,
        environment: dict[str, str] | None = None,
        working_dir: str | pathlib.PurePath | None = None,
        timeout: float | None = None,
        user_id: int | None = None,
        user: str | None = None,
        group_id: int | None = None,
        group: str | None = None,
        stdin: str | bytes | TextIO | BinaryIO | None = None,
        stdout: TextIO | BinaryIO | None = None,
        stderr: TextIO | BinaryIO | None = None,
        encoding: str | None = 'utf-8',
        combine_stderr: bool = False,
    ) -> ExecProcess[Any]:
        r"""Execute the given command on the remote system.

        Two method signatures are shown because this method returns an
        :class:`ExecProcess` that deals with strings if ``encoding`` is
        specified (the default ), or one that deals with bytes if ``encoding``
        is set to ``None``.

        Most of the parameters are explained in the "Parameters" section
        below, however, input/output handling is a bit more complex. Some
        examples are shown below::

            # These two lines are related to documentation testing, not exec()
            >>> import pytest
            >>> pytest.skip('these examples require a running Pebble')

            # Simple command with no output; just check exit code
            >>> process = client.exec(['send-emails'])
            >>> process.wait()

            # Fetch output as string
            >>> process = client.exec(['python3', '--version'])
            >>> version, _ = process.wait_output()
            >>> print(version)
            Python 3.8.10

            # Fetch both stdout and stderr as strings
            >>> process = client.exec(['pg_dump', '-s', ...])
            >>> schema, logs = process.wait_output()

            # Stream input from a string and write output to files
            >>> stdin = 'foo\nbar\n'
            >>> with open('out.txt', 'w') as out, open('err.txt', 'w') as err:
            ...     process = client.exec(['awk', '{ print toupper($0) }'],
            ...                           stdin=stdin, stdout=out, stderr=err)
            ...     process.wait()
            >>> open('out.txt').read()
            'FOO\nBAR\n'
            >>> open('err.txt').read()
            ''

            # Real-time streaming using ExecProcess.stdin and ExecProcess.stdout
            >>> process = client.exec(['cat'])
            >>> def stdin_thread():
            ...     for line in ['one\n', '2\n', 'THREE\n']:
            ...         process.stdin.write(line)
            ...         process.stdin.flush()
            ...         time.sleep(1)
            ...     process.stdin.close()
            ...
            >>> threading.Thread(target=stdin_thread).start()
            >>> for line in process.stdout:
            ...     print(datetime.datetime.now().strftime('%H:%M:%S'), repr(line))
            ...
            16:20:26 'one\n'
            16:20:27 '2\n'
            16:20:28 'THREE\n'
            >>> process.wait()  # will return immediately as stdin was closed

            # Show exception raised for non-zero return code
            >>> process = client.exec(['ls', 'notexist'])
            >>> out, err = process.wait_output()
            Traceback (most recent call last):
              ...
            ExecError: "ls" returned exit code 2
            >>> exc = sys.last_value
            >>> exc.exit_code
            2
            >>> exc.stdout
            ''
            >>> exc.stderr
            "ls: cannot access 'notfound': No such file or directory\n"

        Args:
            command: Command to execute: the first item is the name (or path)
                of the executable, the rest of the items are the arguments.
            service_context: If specified, run the command in the context of
                this service. Specifically, inherit its environment variables,
                user/group settings, and working directory. The other exec
                options will override the service context; ``environment``
                will be merged on top of the service's.
            environment: Environment variables to pass to the process.
            working_dir: Working directory to run the command in. If not set,
                Pebble uses the target user's $HOME directory (and if the user
                argument is not set, $HOME of the user Pebble is running as).
            timeout: Timeout in seconds for the command execution, after which
                the process will be terminated. If not specified, the
                execution never times out.
            user_id: User ID (UID) to run the process as.
            user: Username to run the process as. User's UID must match
                user_id if both are specified.
            group_id: Group ID (GID) to run the process as.
            group: Group name to run the process as. Group's GID must match
                group_id if both are specified.
            stdin: A string or readable file-like object that is sent to the
                process's standard input. If not set, the caller can write
                input to :attr:`ExecProcess.stdin` to stream input to the
                process.
            stdout: A writable file-like object that the process's standard
                output is written to. If not set, the caller can use
                :meth:`ExecProcess.wait_output` to capture output as a string,
                or read from :meth:`ExecProcess.stdout` to stream output from
                the process.
            stderr: A writable file-like object that the process's standard
                error is written to. If not set, the caller can use
                :meth:`ExecProcess.wait_output` to capture error output as a
                string, or read from :meth:`ExecProcess.stderr` to stream
                error output from the process. Must be None if combine_stderr
                is ``True``.
            encoding: If encoding is set (the default is UTF-8), the types
                read or written to stdin/stdout/stderr are str, and encoding
                is used to encode them to bytes. Output bytes that can't be
                decoded are replaced with the U+FFFD replacement character.
                If encoding is None, the types read or written are raw bytes.
            combine_stderr: If true, process's stderr output is combined into
                its stdout (the stderr argument must be None). If false,
                separate streams are used for stdout and stderr.

        Returns:
            A Process object representing the state of the running process.
            To wait for the command to finish, the caller will typically call
            :meth:`ExecProcess.wait` if stdout/stderr were provided as
            arguments to :meth:`exec`, or :meth:`ExecProcess.wait_output` if
            not.

        Raises:
            APIError: if an error occurred communicating with pebble, or if the command is not
                found.
            ExecError: if the command exits with a non-zero exit code.
        """
        with self._start_span('pebble exec') as span:
            if not isinstance(command, list) or not all(isinstance(s, str) for s in command):
                raise TypeError(f'command must be a list of str, not {type(command).__name__}')
            if len(command) < 1:
                raise ValueError('command must contain at least one item')
            span.set_attribute('executable', command[0])

            if stdin is not None:
                if isinstance(stdin, str):
                    if encoding is None:
                        raise ValueError('encoding must be set if stdin is str')
                    stdin = io.BytesIO(stdin.encode(encoding))
                elif isinstance(stdin, bytes):
                    if encoding is not None:
                        raise ValueError('encoding must be None if stdin is bytes')
                    stdin = io.BytesIO(stdin)
                elif not hasattr(stdin, 'read'):
                    raise TypeError('stdin must be str, bytes, or a readable file-like object')

            if combine_stderr and stderr is not None:
                raise ValueError('stderr must be None if combine_stderr is True')

            body = {
                'command': command,
                'service-context': service_context,
                'environment': environment or {},
                'working-dir': str(working_dir) if working_dir is not None else None,
                'timeout': _format_timeout(timeout) if timeout is not None else None,
                'user-id': user_id,
                'user': user,
                'group-id': group_id,
                'group': group,
                'split-stderr': not combine_stderr,
            }
            resp = self._request('POST', '/v1/exec', body=body)
            change_id = resp['change']
            task_id = resp['result']['task-id']

            stderr_ws: _WebSocket | None = None
            connected: list[_WebSocket] = []
            try:
                control_ws = self._connect_websocket(task_id, 'control')
                connected.append(control_ws)
                stdio_ws = self._connect_websocket(task_id, 'stdio')
                connected.append(stdio_ws)
                if not combine_stderr:
                    stderr_ws = self._connect_websocket(task_id, 'stderr')
                    connected.append(stderr_ws)
            except (websocket.WebSocketException, OSError) as e:
                # Error connecting to websockets, probably due to the exec/change
                # finishing early with an error. Close any websockets that did
                # connect, then call wait_change to pick up the change error.
                for ws in connected:
                    ws.shutdown()
                change = self.wait_change(ChangeID(change_id))
                if change.err:
                    raise ChangeError(change.err, change) from e
                raise ConnectionError(f'unexpected error connecting to websockets: {e}') from e

            cancel_stdin: Callable[[], None] | None = None
            cancel_reader: int | None = None
            threads: list[threading.Thread] = []
            stdin_thread: threading.Thread | None = None
            stdin_errors: list[Exception] = []
            output_errors: list[Exception] = []
            finished = threading.Event()

            if stdin is not None:
                if _has_fileno(stdin):
                    # Create a pipe so _reader_to_websocket can select() on the
                    # reader as well as this cancel_reader; when we write anything
                    # to cancel_writer it'll trigger the select and end the thread.
                    cancel_reader, cancel_writer = os.pipe()

                    def _cancel_stdin() -> None:
                        os.write(cancel_writer, b'x')  # doesn't matter what we write
                        os.close(cancel_writer)

                    cancel_stdin = _cancel_stdin

                stdin_thread = _start_thread(
                    _reader_to_websocket,
                    stdin,
                    stdio_ws,
                    encoding,
                    cancel_reader,
                    errors=stdin_errors,
                    control_ws=control_ws,
                    finished=finished,
                )
                threads.append(stdin_thread)
                process_stdin = None
            else:
                process_stdin = _WebsocketWriter(stdio_ws)
                if encoding is not None:
                    process_stdin = io.TextIOWrapper(process_stdin, encoding=encoding, newline='')  # type: ignore

            if stdout is not None:
                t = _start_thread(_websocket_to_writer, stdio_ws, stdout, encoding, output_errors)
                threads.append(t)
                process_stdout = None
            else:
                process_stdout = _WebsocketReader(stdio_ws, encoding)
                if encoding is not None:
                    # wait_output() reads this in a thread, where a decoding
                    # error would be lost, along with all of the output.
                    process_stdout = io.TextIOWrapper(
                        process_stdout,  # type: ignore
                        encoding=encoding,
                        errors='replace',
                        newline='',
                    )

            process_stderr = None
            if not combine_stderr:
                if stderr is not None:
                    t = _start_thread(
                        _websocket_to_writer, stderr_ws, stderr, encoding, output_errors
                    )
                    threads.append(t)
                else:
                    ws = typing.cast('_WebSocket', stderr_ws)
                    process_stderr = _WebsocketReader(ws, encoding)
                    if encoding is not None:
                        process_stderr = io.TextIOWrapper(
                            process_stderr,  # type: ignore
                            encoding=encoding,
                            errors='replace',
                            newline='',
                        )

            process: ExecProcess[Any] = ExecProcess[Any](
                stdin=process_stdin,  # type: ignore
                stdout=process_stdout,  # type: ignore
                stderr=process_stderr,  # type: ignore
                client=self,
                timeout=timeout,
                stdio_ws=stdio_ws,
                stderr_ws=stderr_ws,
                control_ws=control_ws,
                command=command,
                encoding=encoding,
                change_id=ChangeID(change_id),
                cancel_stdin=cancel_stdin,
                cancel_reader=cancel_reader,
                threads=threads,
                stdin_thread=stdin_thread,
                output_errors=output_errors,
                stdin_errors=stdin_errors,
                finished=finished,
            )
            return process

    def _connect_websocket(self, task_id: str, websocket_id: str) -> _WebSocket:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        # Set socket timeout to a short timeout during connection phase, in
        # case the Pebble side times out (5s), so this side doesn't hang. See:
        # https://github.com/canonical/operator/issues/1246
        sock.settimeout(self.timeout)
        try:
            sock.connect(self.socket_path)
            url = self._websocket_url(task_id, websocket_id)
            # The stdin thread can send on the control websocket while the
            # caller does; websocket-client only locks sends by default from 1.2.
            ws: _WebSocket = websocket.WebSocket(  # type: ignore
                skip_utf8_validation=True, enable_multithread=True
            )
            ws.connect(url, socket=sock)
        except BaseException:
            sock.close()
            raise
        # Reset to no timeout so connection can be "long polling" when data is
        # being received.
        sock.settimeout(None)
        return ws

    def _websocket_url(self, task_id: str, websocket_id: str) -> str:
        base_url = self.base_url.replace('http://', 'ws://')
        url = f'{base_url}/v1/tasks/{task_id}/websocket/{websocket_id}'
        return url

    def send_signal(self, sig: int | str, services: Iterable[str]) -> None:
        """Send the given signal to the list of services named.

        Args:
            sig: Name or number of signal to send, for example ``"SIGHUP"``, ``1``, or
                ``signal.SIGHUP``.
            services: Non-empty list of service names to send the signal to.

        Raises:
            APIError: If any of the services are not in the plan or are not
                currently running.
        """
        with self._start_span('pebble send_signal') as span:
            if isinstance(services, (str, bytes)) or not hasattr(services, '__iter__'):
                raise TypeError(
                    f'services must be of type Iterable[str], not {type(services).__name__}'
                )
            services = list(services)
            for s in services:
                if not isinstance(s, str):
                    raise TypeError(f'service names must be str, not {type(s).__name__}')

            if isinstance(sig, int):
                sig = signal.Signals(sig).name

            body = {
                'signal': sig,
                'services': services,
            }
            span.set_attributes(body)
            self._request('POST', '/v1/signals', body=body)

    def get_checks(
        self, level: CheckLevel | None = None, names: Iterable[str] | None = None
    ) -> list[CheckInfo]:
        """Get the check status for the configured checks.

        Args:
            level: Optional check level to query for (default is to fetch
                checks with any level).
            names: Optional list of check names to query for. If not specified
                or empty, fetch all checks.

        Returns:
            List of :class:`CheckInfo` objects.
        """
        with self._start_span('pebble get_checks') as span:
            query: dict[str, Any] = {}
            if level is not None:
                query['level'] = level.value
            if names:
                query['names'] = list(names)
            span.set_attributes(query)
            resp = self._request('GET', '/v1/checks', query)
            return [CheckInfo.from_dict(info) for info in resp['result']]

    def start_checks(self, checks: Iterable[str]) -> list[str]:
        """Start checks by name.

        .. jujuadded:: 3.6.4

        Args:
            checks: Non-empty list of checks to start.

        Returns:
            Set of check names that were started. Checks that were already
            running will not be included.
        """
        return self._checks_action('start', checks)

    def stop_checks(self, checks: Iterable[str]) -> list[str]:
        """Stop checks by name.

        .. jujuadded:: 3.6.4

        Args:
            checks: Non-empty list of checks to stop.

        Returns:
            Set of check names that were stopped. Checks that were already
            inactive will not be included.
        """
        return self._checks_action('stop', checks)

    def notify(
        self,
        type: NoticeType,
        key: str,
        *,
        data: dict[str, str] | None = None,
        repeat_after: datetime.timedelta | None = None,
    ) -> str:
        """Record an occurrence of a notice with the specified options.

        Args:
            type: Notice type (currently only "custom" notices are supported).
            key: Notice key; must be in "example.com/path" format.
            data: Data fields for this notice.
            repeat_after: Only allow this notice to repeat after this duration
                has elapsed (the default is to always repeat).

        Returns:
            The notice's ID.
        """
        with self._start_span('pebble notify') as span:
            span.set_attributes({'type': type.value, 'key': key})
            body: dict[str, Any] = {
                'action': 'add',
                'type': type.value,
                'key': key,
            }
            if data is not None:
                body['data'] = data
            if repeat_after is not None:
                body['repeat-after'] = _format_timeout(repeat_after.total_seconds())
                span.set_attribute('repeat_after', _format_timeout(repeat_after.total_seconds()))
            resp = self._request('POST', '/v1/notices', body=body)
            return resp['result']['id']

    def get_notice(self, id: str) -> Notice:
        """Get details about a single notice by ID.

        Raises:
            APIError: if a notice with the given ID is not found (``code`` 404)
        """
        with self._start_span('pebble get_notice') as span:
            span.set_attribute('id', id)
            resp = self._request('GET', f'/v1/notices/{id}')
            return Notice.from_dict(resp['result'])

    def get_notices(
        self,
        *,
        users: NoticesUsers | None = None,
        user_id: int | None = None,
        types: Iterable[NoticeType | str] | None = None,
        keys: Iterable[str] | None = None,
    ) -> list[Notice]:
        """Query for notices that match all of the provided filters.

        Pebble returns notices that match all of the filters, for example, if
        called with ``types=[NoticeType.CUSTOM], keys=["example.com/a"]``,
        Pebble will only return custom notices that also have key "example.com/a".

        If no filters are specified, return notices viewable by the requesting
        user (notices whose ``user_id`` matches the requester UID as well as
        public notices).

        Note that the "after" filter is not yet implemented, as it's not
        needed right now and it's hard to implement correctly with Python's
        datetime type, which only has microsecond precision (and Go's Time
        type has nanosecond precision).

        Args:
            users: Change which users' notices to return (instead of returning
                notices for the current user).
            user_id: Filter for notices for the specified user, including
                public notices (only works for Pebble admins).
            types: Filter for notices with any of the specified types. If
                empty, do not filter by type.
            keys: Filter for notices with any of the specified keys. If empty,
                do not filter by key.
        """
        with self._start_span('pebble get_notices') as span:
            query: dict[str, str | list[str]] = {}
            if users is not None:
                query['users'] = users.value
            if user_id is not None:
                query['user-id'] = str(user_id)
            if types is not None:
                types_value = [(t.value if isinstance(t, NoticeType) else t) for t in types]
                query['types'] = types_value
            if keys is not None:
                keys = list(keys)
                query['keys'] = keys
            span.set_attributes(query)
            resp = self._request('GET', '/v1/notices', query)
            return [Notice.from_dict(info) for info in resp['result']]

    def get_identities(self) -> dict[str, Identity]:
        """Get all identities in Pebble.

        .. jujuadded:: 3.6.4

        Returns:
            A dict mapping identity names to :class:`Identity` objects.
        """
        with self._start_span('pebble get_identities'):
            resp = self._request('GET', '/v1/identities')
            result = resp['result']
            return {name: Identity.from_dict(d) for name, d in result.items()}

    def replace_identities(self, identities: Mapping[str, IdentityDict | Identity | None]) -> None:
        """Replace the named identities in Pebble with the given ones.

        Add those identities if they don't exist, or remove them if the dict value is None.

        .. jujuadded:: 3.6.4

        Args:
            identities: A dict mapping identity names to dicts or :class:`Identity` objects.
        """
        with self._start_span('pebble replace_identities'):
            identities_dict = {
                name: identity.to_dict() if isinstance(identity, Identity) else identity
                for name, identity in identities.items()
            }

            body = {'action': 'replace', 'identities': identities_dict}
            self._request('POST', '/v1/identities', body=body)

    def remove_identities(self, identities: Iterable[str]) -> None:
        """Remove the named identities in Pebble.

        .. jujuadded:: 3.6.4

        Args:
            identities: A set of identity names to remove.
        """
        with self._start_span('pebble remove_identities'):
            identities_dict = {name: None for name in identities}
            body = {'action': 'remove', 'identities': identities_dict}
            self._request('POST', '/v1/identities', body=body)


class _FilesParser:
    """A limited purpose multi-part parser backed by files for memory efficiency."""

    def __init__(self, boundary: bytes | str):
        self._response: _FilesResponse | None = None  # externally managed
        self._part_type: Literal['response', 'files'] | None = None  # externally managed
        self._headers: email.message.Message | None = None  # externally managed
        self._files: dict[str, _Tempfile] = {}

        # Prepare the MIME multipart boundary line patterns.
        if isinstance(boundary, str):
            boundary = boundary.encode()

        # State vars, as we may enter the feed() function multiple times.
        self._response_data = bytearray()

        self._max_lookahead = 8 * 1024 * 1024

        self._parser = _MultipartParser(
            boundary, self._process_header, self._process_body, max_lookahead=self._max_lookahead
        )

        # RFC 2046 says that the boundary string needs to be preceded by a CRLF.
        # Unfortunately, the request library's header parsing logic strips off one of
        # these, so we'll prime the parser buffer with that missing sequence.
        self._parser.feed(b'\r\n')

    def _process_header(self, data: bytearray) -> None:
        # The bytes parser replaces anything outside ASCII in a header value,
        # which loses a non-ASCII path. Pebble sends the headers as UTF-8.
        parser = email.parser.FeedParser()
        parser.feed(data.decode('utf-8', 'replace'))
        self._headers = parser.close()

        content_disposition = self._headers.get_content_disposition()
        if content_disposition != 'form-data':
            raise ProtocolError(f'unexpected content disposition: {content_disposition!r}')

        name = self._headers.get_param('name', header='content-disposition')
        if name == 'files':
            # Not get_filename(), because that strips leading and trailing
            # whitespace, which can be part of the path.
            filename = self._headers.get_param('filename', header='content-disposition')
            if isinstance(filename, tuple):
                filename = email.utils.collapse_rfc2231_value(filename)
            if filename is None:
                raise ProtocolError('multipart "files" part missing filename')
            self._prepare_tempfile(filename)
        elif name != 'response':
            raise ProtocolError(f'unexpected name in content-disposition header: {name!r}')

        self._part_type = typing.cast('Literal["response", "files"]', name)

    def _process_body(self, data: bytearray, done: bool = False) -> None:
        if self._part_type == 'response':
            self._response_data.extend(data)
            if done:
                if len(self._response_data) > self._max_lookahead:
                    raise ProtocolError('response end marker not found')
                resp = json.loads(self._response_data.decode())
                self._response = typing.cast('_FilesResponse', resp)
                self._response_data = bytearray()
        elif self._part_type == 'files':
            if done:
                # This is the final write.
                outfile = self._get_open_tempfile()
                outfile.write(data)
                outfile.close()
                self._headers = None
            else:
                # Not the end of file data yet. Don't open/close file for intermediate writes
                outfile = self._get_open_tempfile()
                outfile.write(data)

    def remove_files(self) -> None:
        """Remove all temporary files on disk."""
        for file in self._files.values():
            os.unlink(file.name)
        self._files.clear()

    def feed(self, data: bytes) -> None:
        """Provide more data to the running parser."""
        self._parser.feed(data)

    def _prepare_tempfile(self, filename: str) -> None:
        tf = tempfile.NamedTemporaryFile(delete=False)  # ruff: ignore[open-file-with-context-handler]
        self._files[filename] = tf
        self.current_filename = filename

    def _get_open_tempfile(self) -> _Tempfile:
        return self._files[self.current_filename]

    def get_response(self) -> _FilesResponse | None:
        """Return the deserialized JSON object from the multipart "response" field."""
        return self._response

    def filenames(self) -> list[str]:
        """Return a list of filenames from the "files" parts of the response."""
        return list(self._files.keys())

    def get_file(self, path: str | pathlib.PurePath, encoding: str | None) -> _TextOrBinaryIO:
        """Return an open file object containing the data."""
        path = str(path)
        mode = 'r' if encoding else 'rb'
        # We're using text-based file I/O purely for file encoding purposes, not for
        # newline normalization.  newline='' serves the line endings as-is.
        newline = '' if encoding else None
        file_io = open(  # ruff: ignore[open-file-with-context-handler]
            self._files[path].name,
            mode,
            encoding=encoding,
            newline=newline,
        )
        # open() returns IO[Any]
        return typing.cast('_TextOrBinaryIO', file_io)


class _MultipartParser:
    def __init__(
        self,
        marker: bytes,
        handle_header: _HeaderHandler,
        handle_body: _BodyHandler,
        max_lookahead: int = 0,
        max_boundary_length: int = 0,
    ):
        r"""Configures a parser for mime multipart messages.

        Args:
            marker: the multipart boundary marker (i.e. in "\r\n--<marker>--\r\n")

            handle_header(data): called once with the entire contents of a part
            header as encountered in data fed to the parser

            handle_body(data, done=False): called incrementally as part body
            data is fed into the parser - its "done" parameter is set to true when
            the body is complete.

            max_lookahead: maximum amount of bytes to buffer when searching for a complete header.

            max_boundary_length: maximum number of bytes that can make up a part
            boundary (e.g. \r\n--<marker>--\r\n")
        """
        self._marker = marker
        self._handle_header = handle_header
        self._handle_body = handle_body
        self._max_lookahead = max_lookahead
        self._max_boundary_length = max_boundary_length

        # Unparsed data. While in a part body, data written to the body handler
        # is removed, so a large body isn't held in memory.
        self._buf = bytearray()
        self._in_body = False  # whether buf starts inside a part body
        self._done = False  # whether we have found the terminal boundary and are done parsing
        self._header_terminator = b'\r\n\r\n'

        # RFC 2046 notes optional "linear whitespace" (e.g. [ \t]+) after the boundary pattern
        # and the optional "--" suffix.  The boundaries strings can be constructed as follows:
        #
        #     boundary = \r\n--<marker>[ \t]+\r\n
        #     terminal_boundary = \r\n--<marker>--[ \t]+\r\n
        #
        # 99 is arbitrarily chosen to represent a max number of linear
        # whitespace characters to help avoid wrongly writing boundary
        # characters into a (temporary) file.
        if not max_boundary_length:
            self._max_boundary_length = len(b'\r\n--' + marker + b'--\r\n') + 99

    def feed(self, data: bytes) -> None:
        """Feeds data incrementally into the parser."""
        if self._done:
            return
        self._buf.extend(data)

        while True:
            if self._in_body:
                # Parse the part body, which continues up to the next boundary.
                i, _, self._done = _next_part_boundary(self._buf, self._marker)
                if i != -1:
                    # Part body is finished.
                    self._handle_body(self._buf[:i], done=True)
                    del self._buf[:i]
                    self._in_body = False
                    if self._done:
                        return  # Terminal boundary reached.
                    continue

                # Write the data that can't be part of a boundary and drop it
                # from the buffer.
                safe_bound = len(self._buf) - self._max_boundary_length
                if safe_bound > 0:
                    self._handle_body(self._buf[:safe_bound])
                    del self._buf[:safe_bound]
                return  # Waiting for more data.

            # Seek to a boundary.
            i, n, self._done = _next_part_boundary(self._buf, self._marker)
            if i == -1 or self._done:
                return  # waiting for more data or terminal boundary reached

            # Parse the part header.
            if self._max_lookahead and len(self._buf) > self._max_lookahead:
                raise ProtocolError('header terminator not found')
            term_index = self._buf.find(self._header_terminator)
            if term_index == -1:
                return  # Waiting for more data.

            start = i + n
            # Data includes the double CRLF at the end of the header.
            end = term_index + len(self._header_terminator)

            self._handle_header(self._buf[start:end])
            del self._buf[:end]
            self._in_body = True


def _next_part_boundary(buf: bytearray, marker: bytes) -> tuple[int, int, bool]:
    """Returns the index of the next boundary marker in buf.

    Returns:
        (index, length, is_terminal) or (-1, -1, False) if no boundary is found.
    """
    prefix = b'\r\n--' + marker
    suffix = b'\r\n'
    terminal_midfix = b'--'

    i = buf.find(prefix)
    if i == -1:
        return -1, -1, False

    # Check the bytes after the prefix in place: slicing would copy the rest of
    # buf on every call.
    pos = i + len(prefix)
    is_terminal = False
    if buf.startswith(terminal_midfix, pos):
        is_terminal = True
        pos += len(terminal_midfix)

    # Note: RFC 2046 notes optional "linear whitespace" (e.g. [ \t]) after the boundary pattern
    # and the optional "--" suffix.
    while pos < len(buf) and buf[pos] in b' \t':
        pos += 1

    if buf.startswith(suffix, pos):
        pos += len(suffix)
        return i, pos - i, is_terminal
    return -1, -1, False
