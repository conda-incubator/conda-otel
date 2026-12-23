# Telemetry schema

[`signal_schema.json`](signal_schema.json) shows the vendor-neutral event and resource fields. Values such as `<string>` are placeholders.

The top-level `schema_version` is the version of this schema document and is not part of the telemetry. It's incremented whenever the schema is modified.

## Events

In the field `event_status`, `captured` means core can capture the event and providers can subscribe to it. No selector matches a `proposal`, including wildcards. Proposed events are subject to change before the status is considered "Captured".

| Event | Status | When it applies |
| --- | --- | --- |
| `install.success` | Captured | An install finishes with a captured request and solver result. Dry runs and download-only runs do not count. |
| `install.packages_not_found` | Captured | An install raises `PackagesNotFoundInChannelsError` and core can extract the requested and missing package names. |
| `create.success` | Captured | A create finishes with a captured request and solver result. Dry runs, download-only runs, `--clone` and `@EXPLICIT` creates do not count. |
| `create.packages_not_found` | Captured | A create raises `PackagesNotFoundInChannelsError` and core can extract the requested and missing package names. |
| `search.success` | Proposal | A package search succeeds. |
| `search.packages_not_found` | Proposal | A package search fails because the requested packages were not found. |

For each captured install or create outcome, core supplies all applicable example attributes except `truncated`. Providers can choose to customize fields before export.

| Attribute | Type | Meaning | Appears in examples |
| --- | --- | --- | --- |
| `command` | string | The conda subcommand: `install`, `create`, or `search`. | All |
| `channels` | array of strings | Channels used for the request. | All |
| `channel_priority` | string | Conda's channel priority mode: `strict`, `flexible`, or `disabled`. | Install and create. |
| `requested_packages` | array of strings | Exact package names from the request, without versions, constraints, or URLs. | All |
| `resolved_packages` | array of strings | Packages the solver selected to link, in `name=version=build` format. | Install and create success |
| `missing_packages` | array of strings | Exact names of packages not found, without raw specs. | Packages-not-found outcomes |
| `exception_name` | string | The exception class name without its module, such as `PackagesNotFoundInChannelsError`. | Packages-not-found outcomes |
| `truncated` | boolean | Whether a telemetry list was shortened to fit a limit. | All |

## Resource attributes

A provider's log records share the same resource attributes. Core adds the runtime values for `conda.version`, `os.type`, and `os.version`, replacing any values the provider supplies for those three fields. The OpenTelemetry SDK can add its own attributes.

| Attribute | Type | Meaning |
| --- | --- | --- |
| `client.sdk.version` | string | Version of the telemetry client supplying the resource. |
| `conda.version` | string | Version of conda running the command. |
| `os.type` | string | Operating system type. |
| `os.version` | string | Operating system version. |
| `platform` | string | Product that sends the signal, not the OS or conda subdir. |
| `python.version` | string | Version of Python running conda. |

The fields `os.type` and `os.version` use OpenTelemetry’s standard attribute names.
