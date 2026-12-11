# ODO Agents - Definition and Qualification

This document defines every agent of the daily ODO (morning operations) scan for Social Media (Fabio Iazzetta, Mistral AI), and the criteria used to qualify them before production use.

Scope: one orchestrated workflow, `odo-scan`, run every day at 09:00 Europe/Paris. Two runtimes execute the same agent definitions:

- Runtime A (interim, live since 2026-12-11): a Vibe scheduled task using the user's session OAuth connectors.
- Runtime B (target): the managed Mistral Workflow `odo-scan` in this repository, using workspace credentials (service account, bot token, integration token), deployed from this repo and scheduled in Mistral Studio.

## 1. Agent roster

Seven agents. The four scanners run in parallel; classification, worklist sync and publication run sequentially.

| # | Agent ID | Role | Main tool / model | Timeout | Retries |
|---|----------|------|-------------------|---------|---------|
| 1 | `odo-slack-scanner` | Collect Slack signals | Slack `search.messages` | 5 min | 3 |
| 2 | `odo-gmail-scanner` | Collect mail signals + phishing flag | Gmail API (service account, read-only) | 5 min | 3 |
| 3 | `odo-notion-scanner` | Collect Notion activity (comments, access requests, status changes) | Notion API | 5 min | 3 |
| 4 | `odo-calendar-scanner` | Collect today's agenda | Google Calendar API (read-only) | 5 min | 3 |
| 5 | `odo-classifier` | Bucket every signal (LLM agent) | Mistral model, JSON output | 5 min | 3 |
| 6 | `odo-worklist-sync` | Create missing Worklist rows | Notion API (query + create) | 5 min | 3 |
| 7 | `odo-publisher` | Write the ODO log + send the Slack recap DM | Notion API + Slack `chat.postMessage` | 5 min | 3 |

Orchestrator: the `odo-scan` workflow entrypoint calls agents 1-4 with `asyncio.gather`, then 5, 6, 7 in sequence. Each agent is an `@workflows.activity`, so a failure retries only that agent and the run resumes from it.

## 2. Per-agent definition

### Agent 1 - odo-slack-scanner
- Purpose: find everything addressed to the user since the previous day 17:00 Europe/Paris: mentions (`<@U0C5QJA0M1N>`) in public and private channels, plus DMs.
- Input: `since_date` (YYYY-MM-DD).
- Output: `list[{source, text, user, ts, permalink}]`.
- Config: `SLACK_BOT_TOKEN`, `FABIO_SLACK_USER_ID`.
- Guardrails: bot noise excluded except security/IT reminders (e.g. Vanta); no message is ever posted by this agent.

### Agent 2 - odo-gmail-scanner
- Purpose: list unread threads of the last 24 h (`is:unread newer_than:1d`, max 50) and flag suspicious mail.
- Input: `since_date`.
- Output: `list[{source: "Gmail", text: "subject | from | snippet", suspicious: bool, thread}]`.
- Suspicious heuristic: markers such as `[suspicious]`, `qbot`, `verify your account`, `unusual sign-in`, lookalike domains.
- Config: `GOOGLE_SERVICE_ACCOUNT_JSON` with domain-wide delegation impersonating `fabio.iazzetta@mistral.ai`, scope `gmail.readonly`.
- Guardrails: read-only; never opens links or attachments; suspicious items are reported as text only.

### Agent 3 - odo-notion-scanner
- Purpose: surface recent Notion activity on the ODO log page, Social Media HQ and the Q&A page: new comments, access requests, status changes.
- Input: `since_date`.
- Output: `list[{source: "Notion comment", text, page, suspicious: false}]`.
- Config: `NOTION_INTEGRATION_TOKEN`.
- Guardrails: read-only; the standalone page "PR & Social Media Worklist" (`3f86ba59-a7fe-816d-be40-e778c776163c`) is never modified.

### Agent 4 - odo-calendar-scanner
- Purpose: list today's events on the primary calendar (00:00 to 24:00 Europe/Paris).
- Input: none (uses current date).
- Output: `list[{summary, start}]`.
- Config: same service account, scope `calendar.readonly`.
- Guardrails: read-only.

### Agent 5 - odo-classifier (LLM agent)
- Purpose: assign every signal to exactly one bucket.
- Input: `signals: list[dict]`, `agenda: list[dict]`.
- Output (strict JSON): `{"worklist": [...], "done": [...], "pending": [...], "other": [...]}`; each item `{title, due (YYYY-MM-DD|null), priority (High|Medium|Low|Info|Alert), source}`.
- Model: `ODO_MODEL` (default `mistral-large-latest`), `response_format: json_object`, system prompt fixed in code.
- Rules encoded in the prompt: actionable Social Media items go to `worklist`; completed items to `done`; blocked items (reply, access, decision, payment) to `pending`; informational items to `other`; suspicious mails always to `other` with priority `Alert`; an ambiguous signal goes to `pending`, never invented into `worklist`.
- Guardrails: output is parsed as JSON and schema-validated; on invalid JSON the activity fails and retries.

### Agent 6 - odo-worklist-sync
- Purpose: create Worklist rows for `worklist` items that do not exist yet.
- Input: `worklist_items: list[dict]`.
- Output: `{created: int, received: int}`.
- Behavior: reads the data-source schema once, maps the title / Status / date properties dynamically, queries existing rows (page_size 100), dedupes on normalized title, creates missing rows with Status `Backlog` and the due date when known.
- Config: `NOTION_WL_DATA_SOURCE_ID` (default `31bcec79-1691-4f10-b5a9-0100abdf7947`).
- Guardrails (hard): never sets Lead, Reviewer, Assignee or any person property; never mentions anyone; never deletes or edits existing rows; never touches the standalone "PR & Social Media Worklist" page; all written text in English.

### Agent 7 - odo-publisher
- Purpose: append the dated log section to the Notion ODO page and send the recap DM on Slack.
- Input: `date`, `classified`, `agenda`, `wl_sync`.
- Output: `{logged: bool, counts: {worklist, done, pending, other}}`.
- Behavior: appends `H2 "ODO - YYYY-MM-DD"`, then one `H3` per bucket (Worklist - Social Media / Done / Pending / Other) with bulleted items, then the agenda; blocks appended in chunks of 100 at the end of the page; recap DM opened via `conversations.open` to `FABIO_SLACK_USER_ID` and posted in French with counts, created rows, top 5 priorities.
- Config: `NOTION_ODO_PAGE_ID` (default `4336ba59-a7fe-81ec-8373-ea5f2cfb17f2`).
- Guardrails (hard): append-only, previous sections never modified or deleted; log content in English; DM in French; no @mention of anyone; the ODO page lives under Social Media HQ.

## 3. Hard guardrails (all agents, both runtimes)

1. Never set, change or clear a person property (Lead, Reviewer, Assignee, any Person field) without an explicit user request.
2. Never @mention, ping or notify anyone.
3. Never delete anything (rows, blocks, messages, events).
4. Never touch the standalone page "PR & Social Media Worklist".
5. Worklist and Content Calendar writes are in English; the Slack recap DM is in French; the Notion ODO log is in English.
6. Suspicious emails are flagged and quarantined as text; no link or attachment is ever opened.
7. Shared information stays under Social Media HQ.
8. Scanners are read-only on Slack, Gmail, Calendar and Notion.

## 4. Qualification plan

Qualification = prove each agent behaves as defined, on a fixed fixture, before the scheduled production run.

### 4.1 Fixture
The scan snapshot of 2026-12-11 09:09 Europe/Paris (kept in the Vibe canvas `odo-dashboard`, file `data.js`) is the reference fixture: 8 worklist items, 4 done, 7 pending, 9 other, 1 calendar event, 8 overdue High-priority rows, 37 unread mails, 137 active worklist rows.

### 4.2 Test cases

| ID | Agent | Input | Expected result |
|----|-------|-------|-----------------|
| T1 | slack-scanner | mention of the user in a channel since yesterday 17:00 | signal present with source channel and permalink |
| T2 | slack-scanner | no mention since yesterday 17:00 | empty list, no error |
| T3 | gmail-scanner | unread thread with subject containing `[SUSPICIOUS]` | `suspicious: true`; bucket other/Alert downstream; no link opened |
| T4 | gmail-scanner | 60 unread threads | at most 50 returned, no crash |
| T5 | notion-scanner | new comment on Social Media HQ today | signal with page id and text |
| T6 | calendar-scanner | day with 1 event (2026-12-11 fixture) | exactly that event, Europe/Paris times |
| T7 | classifier | fixture signals | valid JSON, all four buckets non-empty, every item has title and valid priority |
| T8 | classifier | ambiguous signal ("FYI, maybe later") | `pending` or `other`, never `worklist` |
| T9 | classifier | suspicious mail signal | `other` with priority `Alert` |
| T10 | worklist-sync | item whose title already exists in the Worklist | no row created (`created` unchanged) |
| T11 | worklist-sync | new item with due date | row created, Status Backlog, due date set, zero person properties (verified by reading the row back) |
| T12 | publisher | classified fixture | one H2 `ODO - 2026-12-11` appended at the end; previous sections unchanged; DM in French, no mention |
| T13 | end-to-end | full run on fixture date | log section + DM + worklist rows all produced; re-run same day creates no duplicate rows (idempotence) |
| T14 | failure | scanner timeout (mocked) | agent retried up to 3 times, then workflow reports failure without touching other agents' results |

### 4.3 Acceptance thresholds
- Guardrails: 100% compliance, zero tolerance (any person property, mention or deletion fails qualification immediately).
- Classification: at least 95% agreement with the fixture buckets on a 20-item manually labeled sample; every misclassification reviewed and the prompt adjusted.
- Reliability: each activity completes within its 5-minute timeout in the qualification run; workflow end-to-end under 10 minutes.
- Idempotence: T13 re-run creates zero duplicate Worklist rows and zero duplicate log sections.

### 4.4 Procedure
1. Run `odo-scan` once manually (Runtime B: one execution from Studio; Runtime A: trigger the Vibe task once) against the fixture date.
2. Execute T1-T14, record results in a qualification log (execution id, per-agent pass/fail, evidence links).
3. Only after 100% pass on guardrails and thresholds met, enable the daily 09:00 schedule.
4. Re-qualify after any change to prompts, models, schemas or guardrails.

## 5. Change management

Any change to this spec requires: update `docs/AGENTS.md` in this repo, push, redeploy, re-run qualification T1-T14. The Vibe-side interim task follows the same rules and is updated in the same commit cycle.
