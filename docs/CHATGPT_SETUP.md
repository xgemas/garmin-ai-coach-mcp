# Configure your own private MCP connection

Start with local stdio as described in the README. A cloned public repository does
not include a working connection to anyone else's server, account, app, or tunnel.
Only requested results leave the local host when your chosen AI client queries it.

## Optional Windows tunnel supervisor

Install a compatible tunnel client separately and configure your own dedicated
Garmin tunnel association and runtime key. The supervisor is Windows-only; local
stdio and loopback HTTP are the portable interfaces. The tunnel client executable
can be on PATH, set in `COACH_TUNNEL_CLIENT` in the process environment, or supplied
explicitly. Run from your project directory:

```powershell
.\.venv\Scripts\python.exe -m garmin_ai_coach.tunnel --tunnel-id YOUR_TUNNEL_ID --tunnel-client 'C:/path/to/tunnel-client.exe'
```

Replace placeholders. The real tunnel ID must be `tunnel_` plus 32 hexadecimal
characters. It is not a credential. Use your own runtime key with tunnel Read and
Use permissions; never an admin key or Garmin API key. The launcher reads the
runtime key from its environment or ignored `.env`, or prompts privately.
`COACH_TUNNEL_CLIENT` is read from the process environment, not `.env`.

The worker receives neither the Garmin nor OpenAI key. A temporary bearer protects
the loopback gateway. The supervisor checks unauthorized-request rejection, exact
discovery of the ten tools, a harmless data-quality call, tunnel readiness, and a
recent successful control-plane poll. A fresh call from your AI client is still
required to verify the complete flow. Keep the host and supervisor running.

If launching outside the project directory, set `COACH_PROJECT_DIR` in the process
environment to your own project root. Private status remains under your data dir.

## Plugin templates

`chatgpt-plugin/garmin-ai-coach/` contains generic manifests, coaching instructions,
and artwork. The committed MCP files deliberately contain `YOUR_GARMIN_TUNNEL_ID`;
they are templates, not a preconfigured or published ChatGPT plugin.

Build your own local archive with:

```powershell
.\.venv\Scripts\python.exe scripts/package_chatgpt_plugin.py --tunnel-id YOUR_TUNNEL_ID
```

The packager validates your ID and inserts it only into the ignored `dist/` archive.
It does not modify the committed templates or publish/install a plugin. Keep the
configured archive private. Register and authorize your own connection using the
supported platform workflow. App-backed registrations are account-specific and
are intentionally absent from this public repository.

Before sharing a connection, review its user audience, platform tunnel permissions,
and the fitness information returned by its tools. A shared bearer is not per-user
identity. Publishing this source repository does not publish a live service.
