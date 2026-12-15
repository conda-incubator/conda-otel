"""Event names and subscription selectors for providers."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable


class Command(StrEnum):
    """Supported conda commands that providers can subscribe to."""

    INSTALL = "install"
    SEARCH = "search"


class Outcome(StrEnum):
    """The outcome of a command."""

    SUCCESS = "success"
    PACKAGES_NOT_FOUND = "packages_not_found"


def event_name(command: Command, outcome: Outcome) -> str:
    """Return the event name for a command and outcome."""
    return f"{command.value}.{outcome.value}"


#: Not every command maps to every outcome, therefore explicitly write
#: the full event list.
#: Note that adding a pair widens existing wildcard subscriptions.
SUPPORTED_COMMAND_OUTCOME_PAIRS: frozenset[tuple[Command, Outcome]] = frozenset(
    {
        (Command.INSTALL, Outcome.SUCCESS),
        (Command.INSTALL, Outcome.PACKAGES_NOT_FOUND),
        (Command.SEARCH, Outcome.SUCCESS),
        (Command.SEARCH, Outcome.PACKAGES_NOT_FOUND),
    }
)


@dataclass(frozen=True)
class EventSelector:
    """Select supported telemetry events by command, outcome, or both.

    Use `exact`, `for_command`, or `for_outcome` to build a selector,
    or use `ALL_EVENTS` to select every supported event.
    """

    @classmethod
    def exact(cls, command: Command, outcome: Outcome) -> EventSelector:
        """Match one registered (command, outcome) pair."""
        return _Exact(command, outcome)

    @classmethod
    def for_command(cls, command: Command) -> EventSelector:
        """Match every outcome of one command, including future ones."""
        return _ForCommand(command)

    @classmethod
    def for_outcome(cls, outcome: Outcome) -> EventSelector:
        """Match one outcome of every command, including future ones."""
        return _ForOutcome(outcome)


@dataclass(frozen=True)
class _Exact(EventSelector):
    """Selector that `EventSelector.exact` returns."""

    command: Command
    outcome: Outcome


@dataclass(frozen=True)
class _ForCommand(EventSelector):
    """Selector that `EventSelector.for_command` returns."""

    command: Command


@dataclass(frozen=True)
class _ForOutcome(EventSelector):
    """Selector that `EventSelector.for_outcome` returns."""

    outcome: Outcome


@dataclass(frozen=True)
class _All(EventSelector):
    """Selector that matches every supported event. Use `ALL_EVENTS`."""


ALL_EVENTS = _All()


def _check(selector: EventSelector) -> None:
    """Raise ValueError when the selector is malformed or unsupported."""
    match selector:
        case _Exact(command=Command() as command, outcome=Outcome() as outcome):
            if (command, outcome) not in SUPPORTED_COMMAND_OUTCOME_PAIRS:
                raise ValueError(f"unsupported event: {command}.{outcome}")
        case _ForCommand(command=Command()) | _ForOutcome(outcome=Outcome()) | _All():
            pass  # Wildcards that match no pair stay valid.
        case _:
            # Rejects `for_command(None)`, a bare `EventSelector()`, and wrong types.
            raise ValueError(f"invalid EventSelector: {selector!r}")


def _matches(selector: EventSelector, command: Command, outcome: Outcome) -> bool:
    """Return True when the selector matches the pair."""
    match selector:
        case _All():
            return True
        case _Exact():
            return selector.command == command and selector.outcome == outcome
        case _ForCommand():
            return selector.command == command
        case _ForOutcome():
            return selector.outcome == outcome
        case _:
            raise ValueError(f"invalid EventSelector: {selector!r}")


def matched_events(events: Iterable[EventSelector]) -> frozenset[str]:
    """Return the names of supported events that any selector matches.

    Raises TypeError when `events` is not an iterable of `EventSelector`.
    Raises ValueError when a selector is malformed or unsupported.
    """
    if isinstance(events, EventSelector):
        raise TypeError("use events=[selector] instead of events=selector")
    if isinstance(events, str | bytes | Mapping):
        raise TypeError(f"events must be a list of EventSelector, not {type(events)}")
    try:
        selectors = list(events)
    except TypeError:
        raise TypeError(f"events must be iterable, not {type(events)}") from None

    for selector in selectors:
        if not isinstance(selector, EventSelector):
            raise TypeError(f"expected EventSelector, got {selector!r}")
        _check(selector)

    return frozenset(
        event_name(command, outcome)
        for command, outcome in SUPPORTED_COMMAND_OUTCOME_PAIRS
        if any(_matches(s, command, outcome) for s in selectors)
    )
