"""Capture conda install and search data and send it as neutral events."""

from __future__ import annotations

import io
import logging
import os
import re
import sys
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass
from functools import lru_cache
from typing import TYPE_CHECKING

from conda.base.context import context
from conda.exceptions import InvalidMatchSpec, PackagesNotFoundInChannelsError
from conda.models.match_spec import MatchSpec

from conda_otel.core import Dispatcher, Event, load_providers
from conda_otel.events import Command, Outcome, event_name

if TYPE_CHECKING:
    from typing import Any

    from conda.models.records import PackageRecord
    from conda.plugins.types import CondaExceptionEvent

logger = logging.getLogger(__name__)


@dataclass
class CommandRequest:
    """State of the current captured conda command.

    Filled by the pre-command hook. For `install` the pre-solve and post-solve
    hooks add the packages. Read and cleared by the exception observer or the
    post-command hook.
    """

    #: True when the setting is on and at least one provider is running.
    #: When False, the later hooks do nothing.
    active: bool = False
    command: Command | None = None
    channels: list[str] | None = None
    requested_names: list[str] | None = None
    resolved_packages: list[str] | None = None


request = CommandRequest()


@lru_cache(maxsize=1)
def get_dispatcher() -> Dispatcher:
    """Load the providers once per process."""
    return Dispatcher(load_providers(context))


def package_names(specs: list[Any]) -> list[str] | None:
    """Return the sorted, unique exact names of the specs.

    Return None if a spec is a URL, is invalid, or has a name outside `[a-z0-9_.-]`.
    """
    names = set()
    for value in specs:
        try:
            spec = MatchSpec(value)
        except InvalidMatchSpec:
            return None
        name = spec.get_exact_value("name")
        if (
            spec.get_raw_value("url")
            or not name
            or not re.fullmatch(r"[a-z0-9_.-]+", name)
        ):
            return None
        names.add(name)
    return sorted(names)


def clear_request() -> None:
    """Reset the captured state."""
    request.active = False
    request.command = None
    request.channels = None
    request.requested_names = None
    request.resolved_packages = None


def read_search_query() -> tuple[list[str], list[str]] | None:
    """Return the exact package names and channels of the running `conda search`.

    conda gives hooks only the command name, so parse `sys.argv` with conda's own
    parser. Return None when no event should be sent: the arguments are not a
    `conda search` (for example conda runs embedded), do not parse, search
    environments (`--envs`) instead of channels, or the query has no exact
    package name (`*scikit*`, `numpy*` or no query).
    """
    from conda.cli.conda_argparse import generate_parser

    try:
        # A parse error prints usage and raises SystemExit. Keep conda's output clean.
        with redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
            args, _ = generate_parser().parse_known_args(sys.argv[1:])
        if args.cmd != "search" or args.envs:
            return None
        names = package_names([args.match_spec])
        if not names:
            return None
        # conda searches only the channel of a `channel::name` query.
        channel = MatchSpec(args.match_spec).get_exact_value("channel")
        channels = [channel.canonical_name] if channel else list(context.channels)
    except (Exception, SystemExit):
        logger.debug("Failed to read the search query.", exc_info=True)
        return None
    return names, channels


def capture_command(command: str) -> None:
    """Pre-command hook: start a new capture.

    Capture only if the setting is on, `OTEL_SDK_DISABLED` is not `true`,
    and at least one provider is running.
    """
    clear_request()
    # Note: this hook must never stop the command, for example if a provider fails.
    try:
        if (
            not context.plugins.conda_otel
            or os.environ.get("OTEL_SDK_DISABLED", "").lower() == "true"
        ):
            return
        kind = Command(command)
        names = None
        channels = None
        if kind is Command.SEARCH:
            query = read_search_query()
            if query is None:
                return
            names, channels = query
        if not get_dispatcher():
            return
        request.active = True
        request.command = kind
        request.requested_names = names
        # Both events use the configured channels, unless the command chose them.
        request.channels = channels if channels is not None else list(context.channels)
    except Exception:
        logger.debug("Telemetry capture is off: it failed to start.", exc_info=True)
        clear_request()


def capture_requested_packages(specs_to_add, _specs_to_remove) -> None:
    """Pre-solve hook: save the requested package names."""
    # Note: this hook must never stop the command.
    try:
        if request.active and request.command is Command.INSTALL:
            request.requested_names = package_names(list(specs_to_add))
    except Exception:
        logger.debug("Failed to capture the requested packages.", exc_info=True)
        clear_request()


def capture_resolved_packages(
    _repodata_fn: str,
    _unlink_precs: tuple[PackageRecord, ...],
    link_precs: tuple[PackageRecord, ...],
) -> None:
    """Post-solve hook: save the packages that will be installed."""
    # Note: this hook must never stop the command.
    try:
        if request.active and request.command is Command.INSTALL:
            request.resolved_packages = [
                f"{record.name}={record.version}={record.build}"
                for record in link_precs
            ]
    except Exception:
        logger.debug("Failed to capture the resolved packages.", exc_info=True)
        clear_request()


def send(event: Event) -> None:
    """Send the event to all providers and flush."""
    dispatcher = get_dispatcher()
    dispatcher.emit(event)
    undelivered = [name for name, ok in dispatcher.flush().items() if not ok]
    if undelivered:
        logger.debug("Event %s was not delivered to: %s", event.name, undelivered)


def report_error(event: CondaExceptionEvent) -> None:
    """Exception observer: send an event when packages are not found.

    Clear the state on every error.
    """
    try:
        command = request.command
        if not request.active or command is None or request.requested_names is None:
            return
        if not isinstance(event.exc_value, PackagesNotFoundInChannelsError):
            return
        missing = package_names(list(event.exc_value.packages))
        if missing is None:
            return
        attributes: dict[str, Any] = {
            "command": command.value,
            "channels": request.channels,
            "requested_packages": request.requested_names,
            "missing_packages": missing,
            "exception_name": event.exc_type.__name__,
        }
        if command is Command.INSTALL:
            attributes["channel_priority"] = str(context.channel_priority)
        send(Event(event_name(command, Outcome.PACKAGES_NOT_FOUND), attributes))
    except Exception as exc:
        logger.debug("Failed to send event for %s", event.exc_type, exc_info=exc)
    finally:
        # Post-command hooks do not run on failure, so clear the state here.
        clear_request()


def report_success(command: str) -> None:
    """Post-command hook: send an event for a finished install or search."""
    try:
        kind = request.command
        if not request.active or kind is None:
            return
        if (
            request.requested_names is None
            or request.channels is None
            or (kind is Command.INSTALL and request.resolved_packages is None)
        ):
            return
        attributes: dict[str, Any] = {
            "command": kind.value,
            "channels": request.channels,
            "requested_packages": request.requested_names,
        }
        if kind is Command.INSTALL:
            # These flags reach this hook when nothing was installed.
            if context.dry_run or context.download_only:
                return
            attributes["channel_priority"] = str(context.channel_priority)
            attributes["resolved_packages"] = request.resolved_packages
        send(Event(event_name(kind, Outcome.SUCCESS), attributes))
    except Exception as exc:
        logger.debug("Failed to send event for %s", command, exc_info=exc)
    finally:
        clear_request()
