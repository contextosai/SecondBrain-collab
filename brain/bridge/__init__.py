"""File-based multi-channel task bridge.

A simple, durable, file-backed inbox/outbox that lets multiple input
channels (CLI, HTTP push, external bot integrations, future voice/chat
bridges) submit work to a single processing loop. Designed for
single-machine, owner-operated deployments where a database or message
broker would be overkill but in-memory queues would lose work on restart.

Layout (under the state directory)::

    <state_dir>/bridge/tasks/    — pending task envelopes (JSON)
    <state_dir>/bridge/results/  — completed results (JSON)
    <state_dir>/bridge/archive/  — archived tasks once result is filed

Each envelope file is named ``<priority>-<ts>-<short-id>.task.json`` so
``sorted()`` naturally yields the highest-priority oldest item first.
"""

from .envelope import TaskEnvelope, ResultEnvelope, parse_task_filename
from .handlers import (
    HandlerContext,
    HandlerFn,
    HandlerRegistry,
    echo_handler,
    fail_handler,
    friction_scan_handler,
    get_default_registry,
    noop_handler,
)
from .markers import (
    DEDUPED_MARKER,
    NO_SEND_MARKER,
    REPLIED_MARKER,
    FILE_MARKER_PREFIXES,
    parse_result_markers,
    ResultBody,
)
from .priority import TaskPriority, default_priority_for_source
from .store import TaskBridge
from .worker import BridgeWorker, WorkerTickReport

__all__ = [
    "TaskBridge",
    "TaskEnvelope",
    "ResultEnvelope",
    "TaskPriority",
    "ResultBody",
    "BridgeWorker",
    "WorkerTickReport",
    "HandlerContext",
    "HandlerFn",
    "HandlerRegistry",
    "echo_handler",
    "noop_handler",
    "fail_handler",
    "friction_scan_handler",
    "get_default_registry",
    "default_priority_for_source",
    "parse_task_filename",
    "parse_result_markers",
    "DEDUPED_MARKER",
    "NO_SEND_MARKER",
    "REPLIED_MARKER",
    "FILE_MARKER_PREFIXES",
]
