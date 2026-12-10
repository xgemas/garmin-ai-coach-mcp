# Community edition validation

Verified on 10 December 2026 in an independent environment. The original installed
application and its source/configuration were not used as the editable package.

- A clean install from `pyproject.toml` succeeded on Windows with Python 3.12.10.
- **126 tests passed** on Python 3.12, including the original synthetic suite,
  explicit timezone/DST behaviour, blank defaults, version consistency, and
  packaging that requires a caller-owned tunnel without changing the templates.
- The preceding public snapshot also passed 125 tests on Python 3.15.2 before the
  final runtime-name/version alignment and added version regression test.
- Ruff lint and formatting checks pass; `pip check` reports no broken requirements.
- The fictional FIT/TCX/GPX/CSV demonstration and ten MCP response examples were
  regenerated using the blank profile and UTC. No Garmin account was contacted.
- Source and wheel packaging is checked for excluded environments, runtime data,
  personal configuration, credentials, account bindings, and developer contact details.

CI is configured for Python 3.12 on Windows and Linux. Local Windows results alone
do not establish Linux results; inspect the repository's Actions runs for those.
The optional foreground tunnel supervisor and Task Scheduler installer remain
Windows-only. Local stdio and loopback HTTP are the portable interfaces.

No cloud deployment, hosted data service, Garmin synchronization, scheduled task,
private plugin update, or app publication is performed by this source release.
