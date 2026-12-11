"""Daily ODO scan workflow for Social Media.

Pipeline (each step is an activity, so a failure retries only that step):
  1. scan_slack / scan_gmail / scan_notion / scan_calendar : collect raw signals.
  2. classify_signals : a Mistral model buckets every signal into
     worklist / done / pending / other.
  3. sync_worklist : create missing Worklist rows (never person properties,
     never mentions, never deletes).
  4. publish_odo : append a dated English section to the Notion ODO log page
     and send a French recap DM on Slack.
"""

from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
from pydantic import BaseModel

import mistralai.workflows as workflows

PARIS = ZoneInfo("Europe/Paris")

SLACK_API = "https://slack.com/api"
NOTION_API = "https://api.notion.com/v1"
NOTION_VERSION = "2022-06-28"

BUCKETS = ["worklist", "done", "pending", "other"]


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


def today_str() -> str:
    return datetime.now(PARIS).strftime("%Y-%m-%d")


def window_24h() -> tuple[str, str]:
    now = datetime.now(PARIS)
    since = now - timedelta(hours=24)
    return since.strftime("%Y-%m-%d"), now.strftime("%Y-%m-%d")


# ---------------------------------------------------------------------------
# Source scanners
# ---------------------------------------------------------------------------


@workflows.activity(start_to_close_timeout=timedelta(minutes=5), retry_policy_max_attempts=3)
async def scan_slack(since_date: str) -> list[dict]:
    """Mentions and DMs of the user since yesterday 17:00 Europe/Paris."""
    token = env("SLACK_BOT_TOKEN")
    user_id = env("FABIO_SLACK_USER_ID", "U0C5QJA0M1N")
    headers = {"Authorization": f"Bearer {token}"}
    query = f"<@{user_id}> after:{since_date}"
    async with httpx.AsyncClient(timeout=30) as http:
        resp = await http.get(
            f"{SLACK_API}/search.messages",
            headers=headers,
            params={"query": query, "sort": "timestamp", "sort_dir": "desc", "count": 100},
        )
        resp.raise_for_status()
        messages = resp.json().get("messages", {}).get("matches", [])
    signals = []
    for m in messages:
        signals.append({
            "source": f"Slack #{m.get('channel', {}).get('name', m.get('channel', {}).get('id', '?'))}",
            "text": m.get("text", ""),
            "user": m.get("user", ""),
            "ts": m.get("ts", ""),
            "permalink": m.get("permalink", ""),
        })
    return signals


@workflows.activity(start_to_close_timeout=timedelta(minutes=5), retry_policy_max_attempts=3)
async def scan_gmail(since_date: str) -> list[dict]:
    """Unread Gmail threads from the last 24h via a workspace service account."""
    from google.oauth2 import service_account
    from googleapiclient.discovery import build

    creds = service_account.Credentials.from_service_account_info(
        json.loads(env("GOOGLE_SERVICE_ACCOUNT_JSON")),
        scopes=[
            "https://www.googleapis.com/auth/gmail.readonly",
            "https://www.googleapis.com/auth/calendar.readonly",
        ],
    ).with_subject("fabio.iazzetta@mistral.ai")
    service = build("gmail", "v1", credentials=creds, cache_discovery=False)
    result = service.users().messages().list(
        userId="me", q="is:unread newer_than:1d", maxResults=50
    ).execute()
    signals = []
    for msg in result.get("messages", []):
        m = service.users().messages().get(
            userId="me", id=msg["id"], format="metadata",
            metadataHeaders=["Subject", "From", "Date"],
        ).execute()
        headers = {h["name"]: h["value"] for h in m.get("payload", {}).get("headers", [])}
        snippet = m.get("snippet", "")
        suspicious = any(
            marker in (headers.get("Subject", "") + snippet).lower()
            for marker in ["[suspicious]", "qbot", "verify your account", "unusual sign-in"]
        )
        signals.append({
            "source": "Gmail",
            "text": f"{headers.get('Subject', '(no subject)')} | {headers.get('From', '?')} | {snippet}",
            "suspicious": suspicious,
            "thread": m.get("threadId", ""),
        })
    return signals


@workflows.activity(start_to_close_timeout=timedelta(minutes=5), retry_policy_max_attempts=3)
async def scan_notion(since_date: str) -> list[dict]:
    """Recent Notion activity: comments on key pages and worklist changes."""
    token = env("NOTION_INTEGRATION_TOKEN")
    headers = {"Authorization": f"Bearer {token}", "Notion-Version": NOTION_VERSION,
               "Content-Type": "application/json"}
    page_ids = [
        env("NOTION_ODO_PAGE_ID", "4336ba59-a7fe-81ec-8373-ea5f2cfb17f2"),
        "3f76ba59-a7fe-8171-bbb8-cea41f00cab5",  # Social Media HQ
        "42a6ba59-a7fe-811f-89d5-cd5c69a04ada",  # Q&A page
    ]
    signals = []
    async with httpx.AsyncClient(timeout=30) as http:
        for page_id in page_ids:
            resp = await http.get(f"{NOTION_API}/blocks/{page_id}/children",
                                  headers=headers, params={"page_size": 20})
            if resp.status_code != 200:
                continue
            for block in resp.json().get("results", []):
                if block.get("type") == "paragraph" and block.get("has_children"):
                    pass
            comments = await http.get(f"{NOTION_API}/comments",
                                      headers=headers, params={"block_id": page_id})
            if comments.status_code == 200:
                for c in comments.json().get("results", []):
                    created = c.get("created_time", "")[:10]
                    if created >= since_date:
                        rich = c.get("rich_text", [])
                        text = "".join(t.get("plain_text", "") for t in rich)
                        signals.append({
                            "source": "Notion comment",
                            "text": text[:300],
                            "page": page_id,
                            "suspicious": False,
                        })
    return signals


@workflows.activity(start_to_close_timeout=timedelta(minutes=5), retry_policy_max_attempts=3)
async def scan_calendar() -> list[dict]:
    """Today's events on the primary calendar (Europe/Paris)."""
    from google.oauth2 import service_account
    from googleapiclient.discovery import build

    creds = service_account.Credentials.from_service_account_info(
        json.loads(env("GOOGLE_SERVICE_ACCOUNT_JSON")),
        scopes=["https://www.googleapis.com/auth/calendar.readonly"],
    ).with_subject("fabio.iazzetta@mistral.ai")
    service = build("calendar", "v3", credentials=creds, cache_discovery=False)
    now = datetime.now(PARIS)
    time_min = now.replace(hour=0, minute=0, second=0).isoformat()
    time_max = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0).isoformat()
    events = service.events().list(
        calendarId="primary", timeMin=time_min, timeMax=time_max,
        singleEvents=True, orderBy="startTime",
    ).execute().get("items", [])
    agenda = []
    for e in events:
        start = e.get("start", {}).get("dateTime") or e.get("start", {}).get("date")
        agenda.append({"summary": e.get("summary", "(no title)"), "start": start})
    return agenda


# ---------------------------------------------------------------------------
# Classification (LLM agent)
# ---------------------------------------------------------------------------


class ClassifiedSignals(BaseModel):
    worklist: list[dict]
    done: list[dict]
    pending: list[dict]
    other: list[dict]


@workflows.activity(start_to_close_timeout=timedelta(minutes=5), retry_policy_max_attempts=3)
async def classify_signals(signals: list[dict], agenda: list[dict]) -> dict:
    """Bucket every signal with a Mistral model. Suspicious mails always go to other/alert."""
    from mistralai import Mistral

    client = Mistral(api_key=env("MISTRAL_API_KEY"))
    system = (
        "You are the ODO classifier for a Social Media lead. Classify each signal into exactly one bucket: "
        "'worklist' (actionable item that belongs in the Social Media worklist), 'done' (completed since the previous scan), "
        "'pending' (blocked: waiting on a reply, an access, a decision, a payment), 'other' (informational; suspicious/phishing mails "
        "always go here with priority 'Alert'). Answer ONLY with JSON: "
        '{"worklist":[{"title","due","priority","source"}],"done":[...],"pending":[...],"other":[...]} '
        "Priority is one of High, Medium, Low, Info, Alert. Due is YYYY-MM-DD or null."
    )
    payload = json.dumps({"signals": signals, "agenda": agenda}, ensure_ascii=False)
    resp = client.chat.complete(
        model=env("ODO_MODEL", "mistral-large-latest"),
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": payload[:60000]},
        ],
        response_format={"type": "json_object"},
    )
    content = resp.choices[0].message.content
    data = json.loads(content)
    for b in BUCKETS:
        data.setdefault(b, [])
    return data


# ---------------------------------------------------------------------------
# Worklist sync
# ---------------------------------------------------------------------------


def notion_headers() -> dict:
    return {"Authorization": f"Bearer {env('NOTION_INTEGRATION_TOKEN')}",
            "Notion-Version": NOTION_VERSION, "Content-Type": "application/json"}


@workflows.activity(start_to_close_timeout=timedelta(minutes=5), retry_policy_max_attempts=3)
async def sync_worklist(worklist_items: list[dict]) -> dict:
    """Create missing Worklist rows. Never sets person properties. Never deletes."""
    ds_id = env("NOTION_WL_DATA_SOURCE_ID", "31bcec79-1691-4f10-b5a9-0100abdf7947")
    async with httpx.AsyncClient(timeout=30) as http:
        schema = await http.get(f"{NOTION_API}/data_sources/{ds_id}", headers=notion_headers())
        schema.raise_for_status()
        props = schema.json().get("properties", {})
        title_prop = next((k for k, v in props.items() if v.get("type") == "title"), "title")
        status_prop = next((k for k, v in props.items() if v.get("type") == "select" and "status" in k.lower()), None)
        date_prop = next((k for k, v in props.items() if v.get("type") == "date"), None)

        existing = await http.post(
            f"{NOTION_API}/data_sources/{ds_id}/query",
            headers=notion_headers(), json={"page_size": 100},
        )
        existing.raise_for_status()
        existing_titles = set()
        for row in existing.json().get("results", []):
            t = row.get("properties", {}).get(title_prop, {}).get("title", [])
            if t:
                existing_titles.add(t[0].get("plain_text", "").strip().lower())

        created = 0
        for item in worklist_items:
            title = item.get("title", "").strip()
            if not title or title.lower() in existing_titles:
                continue
            properties: dict = {title_prop: {"title": [{"text": {"content": title[:200]}}]}}
            if status_prop:
                properties[status_prop] = {"select": {"name": "Backlog"}}
            if date_prop and item.get("due"):
                properties[date_prop] = {"date": {"start": item["due"]}}
            body = {
                "parent": {"data_source_id": ds_id},
                "properties": properties,
            }
            resp = await http.post(f"{NOTION_API}/pages", headers=notion_headers(), json=body)
            if resp.status_code in (200, 201):
                created += 1
            else:
                print("worklist create failed:", resp.status_code, resp.text[:200])
    return {"created": created, "received": len(worklist_items)}


# ---------------------------------------------------------------------------
# Publish (Notion log + Slack DM)
# ---------------------------------------------------------------------------


def md_blocks(date: str, classified: dict, agenda: list[dict]) -> list[dict]:
    blocks: list[dict] = [
        {"object": "block", "type": "heading_2", "heading_2": {"rich_text": [{"type": "text", "text": {"content": f"ODO - {date}"}}]}},
    ]
    labels = {
        "worklist": "Worklist - Social Media",
        "done": "Done",
        "pending": "Pending",
        "other": "Other",
    }
    for b in BUCKETS:
        blocks.append({"object": "block", "type": "heading_3", "heading_3": {"rich_text": [{"type": "text", "text": {"content": labels[b]}}]}})
        items = classified.get(b, [])
        if not items:
            blocks.append({"object": "block", "type": "paragraph", "paragraph": {"rich_text": [{"type": "text", "text": {"content": "(none)"}}]}})
            continue
        for it in items[:30]:
            line = it.get("title", "")[:180]
            extra = []
            if it.get("due"):
                extra.append(f"due {it['due']}")
            if it.get("priority"):
                extra.append(str(it["priority"]))
            if it.get("source"):
                extra.append(str(it["source"]))
            if extra:
                line += " (" + ", ".join(extra) + ")"
            blocks.append({"object": "block", "type": "bulleted_list_item", "bulleted_list_item": {"rich_text": [{"type": "text", "text": {"content": line}}]}})
    if agenda:
        blocks.append({"object": "block", "type": "heading_3", "heading_3": {"rich_text": [{"type": "text", "text": {"content": "Agenda"}}]}})
        for ev in agenda:
            blocks.append({"object": "block", "type": "bulleted_list_item", "bulleted_list_item": {"rich_text": [{"type": "text", "text": {"content": f"{ev.get('start', '')} - {ev.get('summary', '')}"[:180]}}]}})
    return blocks


@workflows.activity(start_to_close_timeout=timedelta(minutes=5), retry_policy_max_attempts=3)
async def publish_odo(date: str, classified: dict, agenda: list[dict], wl_sync: dict) -> dict:
    """Append the dated English section to the ODO log page, then DM a French recap."""
    page_id = env("NOTION_ODO_PAGE_ID", "4336ba59-a7fe-81ec-8373-ea5f2cfb17f2")
    blocks = md_blocks(date, classified, agenda)
    async with httpx.AsyncClient(timeout=30) as http:
        for i in range(0, len(blocks), 100):
            resp = await http.patch(
                f"{NOTION_API}/blocks/{page_id}/children",
                headers=notion_headers(), json={"children": blocks[i:i + 100]},
            )
            resp.raise_for_status()

        token = env("SLACK_BOT_TOKEN")
        user_id = env("FABIO_SLACK_USER_ID", "U0C5QJA0M1N")
        slack_headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        conv = await http.post(f"{SLACK_API}/conversations.open",
                               headers=slack_headers, json={"users": user_id})
        channel = conv.json()["channel"]["id"]
        counts = {b: len(classified.get(b, [])) for b in BUCKETS}
        top = [it.get("title", "") for it in classified.get("worklist", [])[:5]]
        lines = [
            f"ODO du {date} : {counts['worklist']} a faire (worklist), {counts['done']} fait, {counts['pending']} en attente, {counts['other']} autre.",
            f"Lignes worklist creees : {wl_sync.get('created', 0)}.",
            "Priorites :",
        ]
        lines += [f"- {t}" for t in top] or ["- (aucune)"]
        await http.post(f"{SLACK_API}/chat.postMessage", headers=slack_headers,
                        json={"channel": channel, "text": "\n".join(lines)})
    return {"logged": True, "counts": counts}


# ---------------------------------------------------------------------------
# Workflow
# ---------------------------------------------------------------------------


class OdoInput(BaseModel):
    date: str = ""


@workflows.workflow.define(
    name="odo-scan",
    workflow_display_name="ODO scan - Social Media",
    workflow_description="Daily 09:00 Europe/Paris scan of Slack, Gmail, Notion and Calendar; updates the Social Media Worklist, the Notion ODO log and sends a Slack recap DM.",
)
class OdoScanWorkflow:
    @workflows.workflow.entrypoint
    async def run(self, input: OdoInput) -> dict:
        date = input.date or today_str()
        since_date, _ = window_24h()

        slack_signals, gmail_signals, notion_signals, agenda = await asyncio.gather(
            scan_slack(since_date),
            scan_gmail(since_date),
            scan_notion(since_date),
            scan_calendar(),
        )
        signals = slack_signals + gmail_signals + notion_signals
        classified = await classify_signals(signals, agenda)
        wl_sync = await sync_worklist(classified.get("worklist", []))
        published = await publish_odo(date, classified, agenda, wl_sync)
        return {"date": date, "signals": len(signals), "worklist_sync": wl_sync, "published": published}
