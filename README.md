# Garmin AI Coach MCP

Local-first training and recovery insights from **your own Garmin data**, exposed
through **ten read-only MCP tools**. Connect an AI assistant to explore progress,
training consistency, sport-specific trends, and data quality. Race goals are
optional; the project is not limited to triathlon coaching.

**Python 3.12+.** File import and the synthetic demo require no Garmin credentials.
Live Garmin synchronization and the Windows tunnel supervisor are optional.
This independent project is not affiliated with or endorsed by Garmin.

## What it does

- Import FIT, TCX, GPX, and documented CSV formats into a local SQLite database.
- Explore swimming, cycling, running, training load, and recovery trends.
- Return units, time ranges, missingness, sample coverage, and metric methods.
- Keep administrative actions in the CLI; MCP tools cannot sync, change account
  settings, upload workouts, or modify your database.

It provides evidence for coaching conversations. It does not automatically
prescribe training, diagnose illness, or establish medical readiness.

## Install

Clone this repository and run commands from its root directory. Create a dedicated
virtual environment so it does not affect an existing Garmin installation.

### Windows PowerShell

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
Copy-Item .env.example .env
Copy-Item config/athlete.example.json config/athlete.json
.\.venv\Scripts\garmin-coach.exe init --profile config/athlete.json
```

### macOS / Linux

```bash
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -e ".[dev]"
cp .env.example .env
cp config/athlete.example.json config/athlete.json
garmin-coach init --profile config/athlete.json
```

In PowerShell examples below, use the executables in `.venv/Scripts/` or activate
the virtual environment first. `python -m garmin_ai_coach.cli` is equivalent to
`garmin-coach`. Use the version ranges in `pyproject.toml` for portable installation;
`requirements-lock.windows-py312.txt` is a reference snapshot of an earlier Windows
development environment, not the cross-platform installation route.

## Try fictional data first

Use a separate demo database so examples do not mix with real training history.
These commands work after activating the environment:

```bash
python scripts/generate_samples.py
garmin-coach --data-dir data/demo init --profile config/athlete.example.json
garmin-coach --data-dir data/demo import sample_data/synthetic_activities.csv sample_data/synthetic_daily_metrics.csv
garmin-coach --data-dir data/demo import --synthetic sample_data/synthetic_steady_ride.fit sample_data/synthetic_run.tcx sample_data/synthetic_track.gpx
garmin-coach --data-dir data/demo summary --days 28 --as-of 2026-11-28
python scripts/export_examples.py
```

The fixed demonstration dates are fictional, not the current user's training.
[Sample provenance](sample_data/README.md) explains the generated fixtures.
[Example MCP responses](examples/mcp_responses.json) come from that demo and a blank
athlete template. Missing thresholds remain missing; supply your own privately
before expecting threshold-based analysis.

## Configure your own profile

The example profile contains no personal measurements, schedule, or race goals.
Edit the ignored `config/athlete.json` and apply it with:

```bash
garmin-coach profile config/athlete.json
```

Set `COACH_TIMEZONE` in your private `.env` and the profile's `timezone` to your own
IANA timezone. UTC is the neutral default. Keep unknown measurements as `null`.
Enter only thresholds you actually know; do not copy synthetic test values.
Environment settings override `.env`. The default private data directory is `data`.

## Import your files

```bash
garmin-coach import /path/to/your/activity.fit
garmin-coach import /path/to/your/run.tcx
garmin-coach import /path/to/your/track.gpx --sport running
garmin-coach import /path/to/your/Activities.csv --timezone UTC --distance-unit km
garmin-coach status
```

Replace paths, timezone, and units with your own. See
[formats and units](docs/IMPORT_FORMATS.md). Unqualified timestamps require an
explicit timezone. Unknown units are not guessed. Untimed GPX routes are not
completed activities. Monitoring-only FIT files are not normalized as daily health.

Imports retain source bytes under the private data directory. Each file validates
before its transaction. Conflicting existing values are preserved with warnings;
correction reconciliation is not automatic. Do not commit the database or exports.

## Connect an MCP client

The portable starting point is stdio. Configure your client with the executable and
private data directory appropriate to your own installation:

```json
{
  "mcpServers": {
    "garmin-ai-coach": {
      "command": "/absolute/path/to/.venv/bin/python",
      "args": ["-m", "garmin_ai_coach.server", "--data-dir", "/absolute/path/to/private-data"]
    }
  }
}
```

On Windows, use `.venv/Scripts/python.exe`. The repository's
[Windows client example](examples/mcp_config.json) uses placeholder paths.
Stdio opens no network listener. A separate local Streamable HTTP option is:

```bash
garmin-coach-mcp --transport streamable-http --port 8765
```

It binds only to `127.0.0.1`. Do not expose this unauthenticated local listener
publicly. For a separately configured authenticated gateway and optional private
ChatGPT connection, read [connection setup](docs/CHATGPT_SETUP.md). Public repository
access does not grant access to any Garmin account or running MCP server.

| Tool | Information |
| --- | --- |
| `get_athlete_profile` | Your configured thresholds, optional goals, and constraints |
| `get_recent_activities` | Bounded activity pages |
| `get_activity_details` | One activity with separately paginated samples and laps |
| `get_training_summary` | Weekly volume, duration, frequency, and recorded consistency |
| `get_recovery_metrics` | Available HRV, resting HR, sleep, and weight trends |
| `get_cycling_analysis` | Power zones and eligible steady-ride decoupling |
| `get_running_analysis` | Pace/HR trends and observed heart-rate zone time |
| `get_swimming_analysis` | Swim frequency, volume, and pace per 100 metres |
| `get_training_load` | Rolling loads separated by calculation method |
| `get_data_quality_status` | Import freshness, missingness, and synthetic-data indicators |

## Optional live synchronization

The adapter is off by default. Review [Garmin setup](docs/GARMIN_SETUP.md), use only
API access permitted for your own account, and put your own key in the ignored
`.env`. No Garmin password is requested. Account eligibility and service behaviour
must be verified separately; the repository supplies no account access.

```bash
garmin-coach sync --start 2026-11-01 --end 2026-11-07
garmin-coach sync --start 2026-11-01 --end 2026-11-07 --with-fit
garmin-coach sync --resume --with-fit
```

The dates are examples; choose your own bounded period. Long ranges use resumable
windows. Original FIT downloads are opt-in. Scheduled refresh is also opt-in:
[Windows scheduling](docs/AUTO_SYNC.md). Nothing installs a task during package
installation, repository cloning, or test execution.

## Interpret results carefully

Missing data stays missing. Different load methods and different HRV measurement
series are not combined. Zone time is based on observed samples; gaps are not
filled. Decoupling requires the documented duration, steadiness, and coverage.
Recorded consistency is not proof of rest on days with no imports. Current
thresholds are used unless a result states otherwise; dated threshold history is
not implemented. See [architecture and formulas](docs/ARCHITECTURE.md).

## Development and validation

```bash
python -m pytest -q
python -m ruff check src tests scripts
python -m ruff format --check src tests scripts
```

Tests use synthetic data and mocked provider responses. They do not authenticate
to Garmin. CI is configured for Python 3.12 on Windows and Linux; see
[validation](docs/VALIDATION.md) for what has actually been run.

Read [security](SECURITY.md), [contribution guidance](CONTRIBUTING.md), and the
[public-release scope](docs/PUBLIC_RELEASE.md). Your own secrets, data, connection
IDs, and configured plugin archives remain outside version control.

## Licence status

**No reuse licence is provided.** The maintainer has chosen to make the source
public without granting an open-source reuse licence. Public visibility alone
does not supply those permissions. See
[GitHub's licensing guidance](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/customizing-your-repository/licensing-a-repository).
