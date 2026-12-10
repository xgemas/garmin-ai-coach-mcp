# Security and private data

Report security issues privately using the repository's Security tab if private
vulnerability reporting is available. If it is unavailable, open an issue asking
for a private reporting channel without posting exploit details or personal data.
Never paste API keys, personal activity exports, database files, or unredacted logs.

The local database, retained raw imports, and athlete configuration contain
sensitive fitness data. SQLite is not encrypted by this application. Use suitable
filesystem permissions, disk encryption, and private backups on your own host.
The default stdio server opens no network listener. Optional HTTP binds only to
loopback; it must not be exposed through an unauthenticated proxy.

All ten MCP tools read the database. Import, synchronization, local configuration,
and scheduled updates are separate CLI operations. Requested MCP results leave
the local machine when an external AI client queries them; choose the client and
sharing controls accordingly. This repository provides no shared account or data.

Create your own API keys and connections. Keep them in an ignored `.env` or your
approved secret store. Revoke exposed keys with their issuer; deleting a file in
a later Git commit does not erase it from previous history.

Coaching outputs describe recorded evidence. They are not medical clearance,
diagnosis, a guaranteed injury prediction, or automatically prescribed treatment.
