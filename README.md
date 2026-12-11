# odo-agents

Daily ODO (morning operations) scan for Fabio Iazzetta, Social Media, Mistral AI.

A Mistral Workflow with dedicated activities (agents) that runs every morning at 09:00 Europe/Paris:

1. `scan_slack`, `scan_gmail`, `scan_notion`, `scan_calendar`: collect raw signals from the four sources (workspace credentials, not personal OAuth).
2. `classify_signals`: a Mistral model classifies every signal into four buckets: Worklist - Social Media, Done, Pending, Other.
3. `sync_worklist`: creates missing rows in the Social Media Worklist (Notion data source). Never sets Lead/Reviewer/Assignee person properties, never mentions anyone, never deletes anything.
4. `publish_odo`: appends a dated section (in English) to the Notion page "Daily ODO - Social Media (auto log)" and sends a recap DM on Slack (in French) to the user.

A companion module `apps/dashboard` serves a small web dashboard that renders the latest ODO section of that Notion page.

## Layout

This repository follows the layout produced by `mistral workflows init`:

- `mistral.json`: declares the modules to the platform.
- `apps/worker`: Python worker (Mistral Workflows SDK v4). Workflows live in `apps/worker/src/worker/workflows/` and are auto-discovered by `worker.entrypoints.worker`.
- `apps/dashboard`: static web dashboard module (Bun server + static page) reading the Notion ODO log.
- `deploy/docker/Dockerfile.worker`: image used by the managed deployment.

If the SDK version on your machine differs, re-scaffold with `mistral workflows init odo-agents` and drop `apps/worker/src/worker/workflows/odo_scan.py` into the generated `apps/worker/src/worker/workflows/` directory; the workflow code itself is scaffold-independent.

## Required secrets (environment variables)

Scheduled managed runs cannot use personal OAuth tokens. Configure workspace credentials as secrets/environment variables on the deployment:

- `MISTRAL_API_KEY`: injected by the platform for managed deployments (service account); needed locally for `mistral dev`.
- `SLACK_BOT_TOKEN`: Slack workspace bot token with `search:read`, `chat:write`, `im:open`, `users:read`.
- `NOTION_INTEGRATION_TOKEN`: internal integration token with access to Social Media HQ, the Worklist and the ODO log page.
- `GOOGLE_SERVICE_ACCOUNT_JSON`: Google Cloud service account JSON with domain-wide delegation, impersonating `fabio.iazzetta@mistral.ai`, scopes: gmail.readonly, calendar.readonly.
- `ODO_MODEL`: optional, defaults to `mistral-large-latest`.
- `FABIO_SLACK_USER_ID`: defaults to `U0C5QJA0M1N`.
- `NOTION_ODO_PAGE_ID`: defaults to `4336ba59-a7fe-81ec-8373-ea5f2cfb17f2` (Daily ODO - Social Media (auto log)).
- `NOTION_WL_DATA_SOURCE_ID`: defaults to `31bcec79-1691-4f10-b5a9-0100abdf7947` (Social Media Worklist data source).

Never commit real values: use `.env` locally (git-ignored) and Studio secrets for deployments.

## Deploy and schedule

1. Create an empty GitHub repository (private is fine; the Mistral GitHub App must be installed on it) and push this project to `main`.
2. From the project root on your machine: `mistral apps deploy` (Mistral CLI, builds the pushed commit, no API key in the repo).
3. In Mistral Studio, create a schedule for the `odo-scan` workflow: cron `0 9 * * *`, timezone `Europe/Paris`. Equivalent API call: create a workflow schedule with `cron_expressions: ["0 9 * * *"]`, `time_zone_name: "Europe/Paris"`.
4. The dashboard module deploys with the same command; open its URL from Studio to see the latest ODO.

Until the managed deployment is live, the same scan runs daily at 09:00 through a Vibe scheduled task in the user's session (user OAuth connectors), logging to the same Notion page.

## Hard rules enforced in code

- Worklist rows never get person properties (Lead/Reviewer/Assignee) and nobody is @mentioned.
- Nothing is ever deleted.
- The standalone page "PR & Social Media Worklist" is never touched.
- Suspicious emails are flagged, never opened (no links, no attachments).
- Notion log content is written in English; the Slack recap DM is in French.
