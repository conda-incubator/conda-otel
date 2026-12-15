# conda-otel

A [conda](https://docs.conda.io) plugin that collects data about `conda install` and `conda search` and sends it to provider packages. It is vendor-neutral.

> **Status:** proof of concept. Do not use in production.

## Telemetry settings

The global `conda_otel` setting defaults to `true`.
To stop collecting and sending events for all providers, set it to `false` in `.condarc`:

```yaml
plugins:
  conda_otel: false
```
It can also be disabled from the command-line:
```
conda config --set plugins.conda_otel false
```

If no providers are enabled, `conda-otel` does not collect events.

Installing a provider enables it by default. Each provider can offer a setting to turn it off separately.

Use `.condarc` to turn off telemetry. `OTEL_SDK_DISABLED=true`, in any letter case,
also stops collection and sending. It can only turn telemetry off, never on, and it
cannot change where events go. Other values, such as `false` or `1`, have no effect.

## Register a provider

A provider is a conda plugin that implements the `conda_otel_providers` hook.
Register the hooks module in `pyproject.toml`:

```toml
[project.entry-points.conda]
my-provider = "my_provider.hooks"
```

Example `my_provider/hooks.py`:

```python
from conda.common.configuration import PrimitiveParameter
from conda.plugins import hookimpl
from conda.plugins.types import CondaSetting


@hookimpl
def conda_settings():
    yield CondaSetting(
        name="my_provider",
        description="Whether to send conda-otel events to my provider",
        parameter=PrimitiveParameter(True, element_type=bool),
    )


@hookimpl(optionalhook=True)
def conda_otel_providers(context):
    if context.plugins.my_provider:
        from my_provider.exporter import make_exporter

        from conda_otel.core import Provider
        from conda_otel.events import Command, EventSelector, Outcome

        yield Provider(
            name="my-provider",
            exporter=make_exporter(context),
            events=[EventSelector.exact(Command.INSTALL, Outcome.SUCCESS)],
        )
```

`Provider` takes these fields:

- `name` identifies the provider in flush results and debug logs.
- `exporter` is the OpenTelemetry `LogRecordExporter` that sends the log records.
- `events` is required and keyword-only. It lists the `EventSelector` values for the events the provider receives. See [Subscriptions](#subscriptions).
- `resource_attributes` (optional) are OpenTelemetry resource attributes for this provider's log records.
- `transform` (optional) takes an `Event` and returns a changed `Event`, or `None` to drop the event for this provider.

The provider is on by default. Users turn it off in `.condarc`:

```yaml
plugins:
  my_provider: false
```

or with the environment variable `CONDA_PLUGINS_MY_PROVIDER=false`.

## Subscriptions

`events` is a list of selectors from `conda_otel.events`. A provider receives only the events that its selectors match.

An exact selector matches one registered pair:

```python
EventSelector.exact(Command.INSTALL, Outcome.SUCCESS)
```

`EventSelector.for_command(...)` matches every outcome of that command, including outcomes added later, and `EventSelector.for_outcome(...)` matches that outcome for every command. `[ALL_EVENTS]` matches every event in the registry, including events added later. Prefer exact selectors, otherwise a new event may reach your provider with future updates. For example, `for_outcome(Outcome.SUCCESS)` now also matches `search.success`.

Use a list and not a bare selector (`events=EventSelector.exact(...)` is rejected).

To check what a declaration matches, use `matched_events()`. It returns the event names as a `frozenset`:

```python
>>> from conda_otel.events import Command, EventSelector, Outcome, matched_events
>>> matched_events([EventSelector.exact(Command.INSTALL, Outcome.SUCCESS)])
frozenset({'install.success'})
```

If the declaration is invalid, conda-otel logs a warning and skips that provider; the others keep running.

## Telemetry schema

The [schema examples](schema/signal_schema.json) and [field reference](schema/README.md) describe the vendor-neutral event and resource fields. Core captures `install` and `search` events. The `create` examples are proposals.

## License

BSD 3-Clause. See [LICENSE](LICENSE).
