# photon-mint

![Python](https://img.shields.io/badge/python-3.13%20%7C%203.14%20%7C%203.15-blue?logo=python&logoColor=white)
![Build](https://img.shields.io/github/actions/workflow/status/wlix13/photon-mint/ci-tests.yaml?label=build&logo=github)
![Lint](https://img.shields.io/github/actions/workflow/status/wlix13/photon-mint/ci-code-quality.yaml?label=lint&logo=github)
![Release](https://img.shields.io/github/v/release/wlix13/photon-mint?logo=github)
![uv](https://img.shields.io/badge/package%20manager-uv-blueviolet?logo=astral)
![Ruff](https://img.shields.io/badge/linter-ruff-orange?logo=ruff)

Personal multi-currency finance and recurring expense tracker running on Cloudflare Python Workers and D1.
Built with FastAPI, Jinja2 and HTMX with zero Node build pipeline.

## Features

- **Multi-currency pockets per card:** Track any number of currency pockets on a single bank card with display-currency toggling.
- **Derived balances with atomic guards:** Balances are derived from `opening_balance_minor + SUM(confirmed effects)` with non-negativity enforced inside SQL statements across D1 batches.
- **Historical per-day FX conversion:** Daily cron ingests rates from Freedom Bank KZ (`freedomkz` when `ALLRATES_API_KEY` is configured) with keyless National Bank of Kazakhstan XML (`nbk`) fallback and gap-fill.
- **Tag-driven recurring tracker & inbox:** Model subscriptions, servers, domains and variable bills with user-defined tags, flat metadata, normalized monthly burn, and a `Needs Attention` confirmation inbox.
- **Cloudflare Access authentication:** Edge Zero Trust identity resolution via `Cf-Access-Authenticated-User-Email` with workspace isolation from day one.
- **Data exports:** Download workspace-scoped CSV (`transactions.csv`) and JSON (`backup.json`) extracts.

## Local development

```bash
uv sync
uv run poe db:migrate:dev     # apply D1 migrations to the local miniflare DB
uv run poe serve:dev          # http://localhost:8787
uv run poe check              # lint, format, import contracts, deps, tests
```

Local secrets live in `.dev.vars` (`ENVIRONMENT=local`, `DEV_USER_EMAIL=...`).
`wrangler.jsonc` is rendered from `wrangler.example.jsonc` via `uv run poe wrangler:render` (reads `.env`); both `wrangler.jsonc` and `.dev.vars` stay gitignored.
Run `uv run poe wrangler:render:check` to verify a rendered config without writing.

## Deploy on Cloudflare

### One-time D1 setup

Run manually (never from CI):

```bash
uv run pywrangler d1 create photon-mint-db
uv run pywrangler d1 migrations apply photon-mint-db --remote
```

### Workers Builds (deploy on push to `main`)

Connect the repo in the Cloudflare dashboard (Workers -> `photon-mint` -> Settings -> Builds), listen on `main`, then set:

- Build command: `uv sync --frozen && uv run poe wrangler:render`
- Deploy command: `uv run pywrangler deploy`
- Build variables:
  - `PHOTON_MINT_D1_DATABASE_ID` (required)
  - `PHOTON_MINT_WORKERS_DEV` (`true` / `false`, default `false`)
  - `PHOTON_MINT_DOMAIN` (activates the `routes` entry, e.g. `mint.example.com`)
  - `PHOTON_MINT_LOGS` (`true` / `false`, default `true`)
  - `PHOTON_MINT_AI_BINDING` (set to `AI` to enable email receipts)
  - `PHOTON_MINT_PLACEMENT` (`smart` on paid plans, activates the `placement` entry)

Before deploying a release with new migrations to an existing database, apply them manually first: `uv run pywrangler d1 migrations apply photon-mint-db --remote`.
Migrations are additive and safe to run while the previous Worker still serves requests.

### Custom domain DNS

The rendered `routes` entry uses `"custom_domain": true`, so `pywrangler deploy` attaches the custom domain and creates the proxied DNS record (and TLS cert) automatically; `dig mint.example.com` resolves as soon as the deploy finishes.
If you ever use a plain string route instead, create the proxied record manually:

```bash
curl -X POST \
  "https://api.cloudflare.com/client/v4/zones/<ZONE_ID>/dns_records" \
  -H "Authorization: Bearer $CLOUDFLARE_API_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"type":"A","name":"mint","content":"192.0.2.1","proxied":true}'
```

### Cloudflare Access (auth)

In production the app trusts only the `Cf-Access-Authenticated-User-Email` header injected by Cloudflare Access after login.
Setup:

1. Zero Trust dashboard -> Access -> Applications -> Add an application -> Self-hosted.
   Name it `photon-mint` and set the application domain to the bare hostname `mint.example.com` (no path, no wildcard).
   The zone `example.com` must be on the account and proxied (the Worker's `custom_domain` route already created the record).
2. Add a policy: Action = Allow, and in Include choose `Emails` with your address (or an email domain).
   The default one-time-PIN identity needs no IdP and the default session duration (24h) works out of the box.
3. Keep `PHOTON_MINT_WORKERS_DEV=false` so `*.workers.dev` stays off; to protect the `workers.dev` hostname too, add it as a second application domain in the same app.

Verify: `curl -I https://mint.example.com/` should return `302` to the `*.cloudflareaccess.com` login; after signing in once in a browser, the app returns `200` and cron triggers run unaffected (they never traverse Access).
`ENVIRONMENT=production` is the default outside local dev.

Static files under `public/` are served by the `ASSETS` binding and edge-cached by Cloudflare; HTML pages are per-user behind Access and are never edge-cached.

## Contributing

See [CONTRIBUTING.md](.github/CONTRIBUTING.md) for the development setup, commit conventions and pull request flow.
