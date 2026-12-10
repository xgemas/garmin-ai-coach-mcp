# Synthetic sample data

Every record in this directory is generated, fictional data. No real Garmin account,
person, route or activity was used. The athlete profile template is blank; any thresholds in synthetic tests are
fictional test inputs, not an uploaded personal profile.

Recreate the files with `python scripts/generate_samples.py`. There are six weeks of
CSV activities and daily measurements, one binary FIT ride, a TCX run and a GPX track.
The coordinates in the GPX are a straight fictional track near the equator.

CSV rows carry `synthetic=true`. FIT, TCX and GPX have no universal synthetic marker:
**always import these examples with `--synthetic`**, into `data/demo`.
The FIT ride and TCX run deliberately overlap CSV summaries to demonstrate enrichment
without duplicating activities. Keep the demo database separate from real imports.
