from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace
from typing import TYPE_CHECKING
from unittest import mock

import conda.plugins.manager as conda_manager
import pytest
from conda.base.context import Context
from conda.exceptions import PackagesNotFoundError, PackagesNotFoundInChannelsError
from conda.models.match_spec import MatchSpec
from conda.plugins.hookspec import CondaSpecs
from conda.plugins.manager import CondaPluginManager
from opentelemetry.sdk._logs.export import InMemoryLogRecordExporter

from conda_otel import capture
from conda_otel import hooks as core_hooks
from conda_otel.core import Dispatcher, Provider
from conda_otel.events import (
    ALL_EVENTS,
    Command,
    EventSelector,
    Outcome,
    matched_events,
)

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path
    from typing import Any


@pytest.fixture
def ctx(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Replace conda's context with the few fields the hooks read."""
    fake = SimpleNamespace(
        plugins=SimpleNamespace(conda_otel=True),
        channels=("conda-forge", "defaults"),
        channel_priority="flexible",
        dry_run=False,
        download_only=False,
    )
    monkeypatch.setattr(capture, "context", fake)
    return fake


@pytest.fixture
def dispatcher(
    monkeypatch: pytest.MonkeyPatch, in_memory: Provider
) -> Iterator[Dispatcher]:
    """Use a dispatcher with the in-memory provider. Clear the state afterwards."""
    d = Dispatcher([in_memory])
    monkeypatch.setattr(capture, "get_dispatcher", lambda: d)
    yield d
    capture.clear_request()


def sent(provider: Provider) -> list[tuple[Any, dict[str, Any]]]:
    """Return the name and attributes of each event the provider exported."""
    return [
        (r.log_record.body, dict(r.log_record.attributes))
        for r in provider.exporter.get_finished_logs()
    ]


def record(name: str, version: str = "1.0", build: str = "0") -> SimpleNamespace:
    """Make a package record with the fields the hooks read."""
    return SimpleNamespace(name=name, version=version, build=build)


def run_install(requested: tuple[str, ...] | list[str] = ("numpy",)) -> None:
    """Run the capture hooks in the order conda calls them."""
    capture.capture_command("install")
    capture.capture_requested_packages(frozenset(requested), frozenset())
    capture.capture_resolved_packages("repodata.json", (), (record("numpy"),))


def drive_success() -> None:
    """Run a successful install through the hooks."""
    run_install()
    capture.report_success("install")


def drive_packages_not_found() -> None:
    """Run an install that reports missing packages through the hooks."""
    run_install(["nope"])
    exc = PackagesNotFoundInChannelsError(["nope"], ["conda-forge"])
    capture.report_error(
        SimpleNamespace(exc_value=exc, exc_type=type(exc), channels=())
    )


@contextmanager
def argv(*args: str) -> Iterator[None]:
    """Run with `sys.argv` as conda sees it for the given arguments."""
    with mock.patch("sys.argv", ["conda", *args]):
        yield


def search_not_found(*spec: str) -> SimpleNamespace:
    """Make the exception event that `conda search` raises for a miss."""
    exc = PackagesNotFoundInChannelsError(
        [MatchSpec(s) for s in spec], ["https://conda.anaconda.org/conda-forge"]
    )
    return SimpleNamespace(exc_value=exc, exc_type=type(exc), channels=())


def drive_search_success() -> None:
    """Run a successful search through the hooks."""
    with argv("search", "numpy"):
        capture.capture_command("search")
    capture.report_success("search")


def drive_search_packages_not_found() -> None:
    """Run a search that finds nothing through the hooks."""
    with argv("search", "nope"):
        capture.capture_command("search")
    capture.report_error(search_not_found("nope"))


CAPTURE_CASES = {
    "install.success": drive_success,
    "install.packages_not_found": drive_packages_not_found,
    "search.success": drive_search_success,
    "search.packages_not_found": drive_search_packages_not_found,
}


@pytest.mark.parametrize("name", list(CAPTURE_CASES))
def test_capture_delivers_each_case(
    ctx: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """Each capture case reaches a provider subscribed only to its event."""
    command, outcome = name.split(".")
    provider = Provider(
        "in-memory",
        InMemoryLogRecordExporter(),
        events=[EventSelector.exact(Command(command), Outcome(outcome))],
    )
    dispatcher = Dispatcher([provider])
    monkeypatch.setattr(capture, "get_dispatcher", lambda: dispatcher)
    CAPTURE_CASES[name]()
    assert dispatcher.flush() == {"in-memory": True}
    ((event_name, _),) = sent(provider)
    assert event_name == name


def test_capture_cases_match_event_names() -> None:
    """Every supported event has a capture case, with no extra cases."""
    assert set(CAPTURE_CASES) == matched_events([ALL_EVENTS])


def test_success_event(
    ctx: SimpleNamespace, dispatcher: Dispatcher, in_memory: Provider
) -> None:
    """A finished install sends one success event and clears the state."""
    run_install()
    capture.report_success("install")
    ((name, attrs),) = sent(in_memory)
    assert name == "install.success"
    assert attrs == {
        "command": "install",
        "channels": ("conda-forge", "defaults"),
        "channel_priority": "flexible",
        "requested_packages": ("numpy",),
        "resolved_packages": ("numpy=1.0=0",),
    }
    assert not capture.request.active


def test_packages_not_found_event(
    ctx: SimpleNamespace, dispatcher: Dispatcher, in_memory: Provider
) -> None:
    """Missing packages send one event and clear the state."""
    run_install(["nope"])
    exc = PackagesNotFoundInChannelsError(["nope"], ["conda-forge"])
    event = SimpleNamespace(exc_value=exc, exc_type=type(exc), channels=("from-event",))
    capture.report_error(event)
    ((name, attrs),) = sent(in_memory)
    assert name == "install.packages_not_found"
    assert attrs["channels"] == ("conda-forge", "defaults")
    assert attrs["missing_packages"] == ("nope",)
    assert attrs["requested_packages"] == ("nope",)
    assert attrs["exception_name"] == "PackagesNotFoundInChannelsError"
    assert not capture.request.active


def test_other_exception_sends_nothing_and_clears_state(
    ctx: SimpleNamespace, dispatcher: Dispatcher, in_memory: Provider
) -> None:
    """Other errors send nothing, but the state is cleared."""
    run_install()
    exc = RuntimeError("boom")
    capture.report_error(
        SimpleNamespace(exc_value=exc, exc_type=type(exc), channels=())
    )
    assert sent(in_memory) == []
    assert not capture.request.active


def test_setting_off_captures_nothing(
    ctx: SimpleNamespace, dispatcher: Dispatcher, in_memory: Provider
) -> None:
    """With the setting off, nothing is captured or sent."""
    ctx.plugins.conda_otel = False
    run_install()
    capture.report_success("install")
    assert sent(in_memory) == []


def test_no_provider_captures_nothing(
    ctx: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no provider, capture does not start."""
    monkeypatch.setattr(capture, "get_dispatcher", lambda: Dispatcher([]))
    capture.capture_command("install")
    assert not capture.request.active


@pytest.mark.parametrize(
    ("env_value", "enabled"),
    [
        (None, True),
        ("false", True),
        ("1", True),
        ("true", False),
        ("TRUE", False),
    ],
)
def test_global_on_off(
    ctx: SimpleNamespace,
    dispatcher: Dispatcher,
    in_memory: Provider,
    monkeypatch: pytest.MonkeyPatch,
    env_value: str | None,
    enabled: bool,
) -> None:
    """`OTEL_SDK_DISABLED` disables capture when it is `true`, in any case."""
    if env_value is None:
        monkeypatch.delenv("OTEL_SDK_DISABLED", raising=False)
    else:
        monkeypatch.setenv("OTEL_SDK_DISABLED", env_value)
    calls = []

    def get_dispatcher() -> Dispatcher:
        """Record the call and return the test dispatcher."""
        calls.append(1)
        return dispatcher

    monkeypatch.setattr(capture, "get_dispatcher", get_dispatcher)
    run_install()
    assert capture.request.active is enabled
    assert calls == ([1] if enabled else [])
    capture.report_success("install")
    assert not capture.request.active
    assert len(sent(in_memory)) == (1 if enabled else 0)


@pytest.mark.parametrize(
    ("condarc", "enabled"),
    [("plugins:\n  conda_otel: false\n", False), ("", True)],
)
def test_condarc_setting_with_real_context(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    in_memory: Provider,
    condarc: str,
    enabled: bool,
) -> None:
    """The real context reads `conda_otel` from `.condarc`. It defaults to `true`."""
    # Use a private manager. The global one loads every installed conda plugin.
    manager = CondaPluginManager()
    manager.add_hookspecs(CondaSpecs)
    manager.register(core_hooks)
    monkeypatch.setattr(conda_manager, "get_plugin_manager", lambda: manager)
    monkeypatch.delenv("OTEL_SDK_DISABLED", raising=False)
    monkeypatch.delenv("CONDA_PLUGINS_CONDA_OTEL", raising=False)
    rc = tmp_path / ".condarc"
    rc.write_text(condarc)
    monkeypatch.setattr(capture, "context", Context(search_path=(rc,)))
    calls = []

    def get_dispatcher() -> Dispatcher:
        """Record the call and return a dispatcher with the in-memory provider."""
        calls.append(1)
        return Dispatcher([in_memory])

    monkeypatch.setattr(capture, "get_dispatcher", get_dispatcher)
    capture.capture_command("install")
    assert capture.request.active is enabled
    assert len(calls) == (1 if enabled else 0)
    capture.clear_request()


@pytest.mark.parametrize("flag", ["dry_run", "download_only"])
def test_no_success_event_when_nothing_is_installed(
    ctx: SimpleNamespace, dispatcher: Dispatcher, in_memory: Provider, flag: str
) -> None:
    """A dry run or download-only run sends no success event."""
    run_install()
    setattr(ctx, flag, True)
    capture.report_success("install")
    assert sent(in_memory) == []


@pytest.mark.parametrize(
    "specs, expected",
    [
        (["numpy>=1", "pandas"], ["numpy", "pandas"]),
        (["https://example.com/x-1.0-0.conda"], None),
        (["Bad Name!"], None),
    ],
)
def test_package_names(specs: list[str], expected: list[str] | None) -> None:
    """Names are exact. A URL or a bad name gives None."""
    assert capture.package_names(specs) == expected


def test_failing_provider_does_not_stop_the_command(
    ctx: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An error while the providers load must not reach conda."""

    def fail() -> None:
        """Raise like a provider that cannot load."""
        raise RuntimeError("boom")

    monkeypatch.setattr(capture, "get_dispatcher", fail)
    capture.capture_command("install")
    assert not capture.request.active


def search_attrs(in_memory: Provider) -> dict[str, Any]:
    """Return the attributes of the one event the provider received."""
    ((_, attrs),) = sent(in_memory)
    return attrs


def test_search_success_event(
    ctx: SimpleNamespace, dispatcher: Dispatcher, in_memory: Provider
) -> None:
    """A search sends names and channels only: no priority or resolved packages."""
    with argv("search", "numpy>=1.2"):
        capture.capture_command("search")
    capture.report_success("search")
    ((name, attrs),) = sent(in_memory)
    assert name == "search.success"
    assert attrs == {
        "command": "search",
        "channels": ("conda-forge", "defaults"),
        "requested_packages": ("numpy",),
    }
    assert not capture.request.active


def test_search_packages_not_found_event(
    ctx: SimpleNamespace, dispatcher: Dispatcher, in_memory: Provider
) -> None:
    """A search with no match sends the missing name and no install fields."""
    with argv("search", "nope"):
        capture.capture_command("search")
    capture.report_error(search_not_found("nope"))
    ((name, attrs),) = sent(in_memory)
    assert name == "search.packages_not_found"
    assert attrs == {
        "command": "search",
        "channels": ("conda-forge", "defaults"),
        "requested_packages": ("nope",),
        "missing_packages": ("nope",),
        "exception_name": "PackagesNotFoundInChannelsError",
    }
    assert not capture.request.active


@pytest.mark.parametrize("extra", [[], ["--skip-flexible-search"]])
def test_flexible_search_miss_reports_the_original_name(
    ctx: SimpleNamespace, dispatcher: Dispatcher, in_memory: Provider, extra: list[str]
) -> None:
    """The flexible retry (`*nunpy*`) does not change the reported name."""
    with argv("search", "nunpy", *extra):
        capture.capture_command("search")
    # conda raises the error with the original spec, not the `*nunpy*` retry.
    capture.report_error(search_not_found("nunpy"))
    attrs = search_attrs(in_memory)
    assert attrs["requested_packages"] == ("nunpy",)
    assert attrs["missing_packages"] == ("nunpy",)


def test_search_with_channel_in_the_query_uses_that_channel(
    ctx: SimpleNamespace, dispatcher: Dispatcher, in_memory: Provider
) -> None:
    """`conda search channel::name` searches only that channel."""
    with argv("search", "conda-forge::numpy"):
        capture.capture_command("search")
    capture.report_success("search")
    attrs = search_attrs(in_memory)
    assert attrs["channels"] == ("conda-forge",)
    assert attrs["requested_packages"] == ("numpy",)


# Synthetic test data. Every secret contains SECRET.
SPEC_WITH_CHANNEL = "https://user:SECRET@host.example/t/SECRET/chan::numpy"


def test_search_channel_credentials_do_not_reach_the_event(
    ctx: SimpleNamespace, dispatcher: Dispatcher, in_memory: Provider
) -> None:
    """Credentials in a `channel::name` query are not sent."""
    with argv("search", SPEC_WITH_CHANNEL):
        capture.capture_command("search")
    capture.report_success("search")
    assert "SECRET" not in str(sent(in_memory))


@pytest.mark.parametrize(
    "query",
    [
        pytest.param(["--envs", "numpy"], id="envs"),
        pytest.param(["*scikit*"], id="wildcard"),
        pytest.param(["numpy*"], id="prefix-wildcard"),
        pytest.param([], id="no-query"),
        pytest.param(["https://example.com/x-1.0-0.conda"], id="url"),
    ],
)
@pytest.mark.parametrize("outcome", ["success", "not_found"])
def test_search_without_an_exact_name_sends_nothing(
    ctx: SimpleNamespace,
    dispatcher: Dispatcher,
    in_memory: Provider,
    query: list[str],
    outcome: str,
) -> None:
    """`--envs` and queries without an exact name send no event and keep no state."""
    with argv("search", *query):
        capture.capture_command("search")
    assert not capture.request.active
    if outcome == "success":
        capture.report_success("search")
    else:
        capture.report_error(search_not_found("numpy"))
    assert sent(in_memory) == []


def test_envs_search_miss_sends_nothing(
    ctx: SimpleNamespace, dispatcher: Dispatcher, in_memory: Provider
) -> None:
    """`--envs` raises the plain error, which is never reported."""
    with argv("search", "--envs", "nope"):
        capture.capture_command("search")
    exc = PackagesNotFoundError([MatchSpec("nope")])
    capture.report_error(SimpleNamespace(exc_value=exc, exc_type=type(exc)))
    assert sent(in_memory) == []


@pytest.mark.parametrize(
    "arguments",
    [
        pytest.param(["install", "numpy"], id="not-a-search"),
        pytest.param(["search", "--no-such-flag"], id="unparsable"),
        pytest.param([], id="empty"),
    ],
)
def test_search_with_unusable_argv_captures_nothing(
    ctx: SimpleNamespace,
    dispatcher: Dispatcher,
    in_memory: Provider,
    capsys: pytest.CaptureFixture[str],
    arguments: list[str],
) -> None:
    """If `sys.argv` is not a search, capture stays off and conda's output is clean."""
    with argv(*arguments):
        capture.capture_command("search")
    capture.report_success("search")
    assert not capture.request.active
    assert sent(in_memory) == []
    assert capsys.readouterr() == ("", "")


def test_search_setting_off_captures_nothing(
    ctx: SimpleNamespace, dispatcher: Dispatcher, in_memory: Provider
) -> None:
    """With the setting off, search is not captured."""
    ctx.plugins.conda_otel = False
    drive_search_success()
    assert sent(in_memory) == []


def test_search_disabled_by_environment_captures_nothing(
    ctx: SimpleNamespace,
    dispatcher: Dispatcher,
    in_memory: Provider,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`OTEL_SDK_DISABLED=true` stops search capture before the argv is read."""
    monkeypatch.setenv("OTEL_SDK_DISABLED", "true")
    with mock.patch.object(capture, "read_search_query") as read:
        drive_search_success()
    read.assert_not_called()
    assert sent(in_memory) == []


def test_search_state_does_not_leak_into_install(
    ctx: SimpleNamespace, dispatcher: Dispatcher, in_memory: Provider
) -> None:
    """Install hooks ignore a search capture, and the next command starts clean."""
    with argv("search", "numpy"):
        capture.capture_command("search")
    capture.capture_requested_packages(frozenset({"other"}), frozenset())
    capture.capture_resolved_packages("repodata.json", (), (record("other"),))
    assert capture.request.requested_names == ["numpy"]
    assert capture.request.resolved_packages is None
    capture.report_success("search")
    assert [e for e, _ in sent(in_memory)] == ["search.success"]
    drive_success()
    assert [e for e, _ in sent(in_memory)] == ["search.success", "install.success"]
    assert "resolved_packages" in sent(in_memory)[1][1]


def test_install_events_are_unchanged_by_search_support(
    ctx: SimpleNamespace, dispatcher: Dispatcher, in_memory: Provider
) -> None:
    """An install after a search still sends the install fields."""
    drive_search_success()
    drive_packages_not_found()
    attrs = sent(in_memory)[1][1]
    assert attrs["command"] == "install"
    assert attrs["channel_priority"] == "flexible"


def test_search_provider_failure_does_not_stop_the_command(
    ctx: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An error while the providers load must not reach conda."""

    def fail() -> None:
        """Raise like a provider that cannot load."""
        raise RuntimeError("boom")

    monkeypatch.setattr(capture, "get_dispatcher", fail)
    with argv("search", "numpy"):
        capture.capture_command("search")
    assert not capture.request.active


def test_search_send_failure_does_not_stop_the_command(
    ctx: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, dispatcher: Dispatcher
) -> None:
    """A failing `send` is swallowed and the state is cleared."""

    def fail(_event: object) -> None:
        """Raise like a broken export."""
        raise RuntimeError("boom")

    monkeypatch.setattr(capture, "send", fail)
    with argv("search", "numpy"):
        capture.capture_command("search")
    capture.report_success("search")
    assert not capture.request.active
    with argv("search", "nope"):
        capture.capture_command("search")
    capture.report_error(search_not_found("nope"))
    assert not capture.request.active
