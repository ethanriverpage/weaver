# Agent API

A small, stable API for assistants and scripts, under `/api/v1`.

## Access

Create a token for each agent, with only the scopes it needs:

```bash
curl -X POST https://weaver.example.com/admin/api-tokens \
  -H "Authorization: Bearer $ADMIN_TOKEN" -H 'Content-Type: application/json' \
  -d '{"label": "Assistant", "scopes": ["read", "write"], "expires_in_days": 365}'
```

`read` lets the agent search and read. `write` also lets it add and edit contacts, relationships, notes, journal entries, interactions and reminders. Nothing in this API deletes or merges anything, and an agent can only rewrite the journal entries and interactions it wrote itself: those have no history to go back to, unlike contacts. The token is shown once; send it as `Authorization: Bearer wvr_pat_…`. The label is how the agent's notes, entries and interactions are attributed.

## Operations

Wherever a request takes a contact id, **`me`** means the contact the operator marked as themselves (`GET /self-contact`; 404 while none is set). That contact's compact view has `is_you: true`. An archived contact has `archived: true`; it's still found and readable.

| Operation | Request | |
|---|---|---|
| `search_contacts` | `GET /api/v1/contacts/search?q=ada analytical&limit=10` | Every word must match a name, nickname, company, title, email, phone (any format), address, website, tag, relationship, note, or the text of an interaction or journal entry about the person ("kitchen remodel"). Accents are ignored. Best name match first. |
| `get_contact` | `GET /api/v1/contacts/{id}` | A compact view: names, organization (the current job), emails, phones, addresses, dates, relationships, tags, the profile fields when set (`gender`, `deceased`, `how_we_met`, `food_preferences`, `past_jobs` with `company`/`title`/`department`/`from`/`to`, `custom_fields` as `{key, value}`), the contact card's notes (with source and date), `last_interaction_at`, a `timeline` of the 20 most recent interactions and journal entries (newest first; `type` is `interaction` or `journal`; a meeting synced from a calendar has `source` `calendar:<job_id>`), `recent_interactions` (the older shape, oldest first, kept for older clients), and the `etag` to send when editing. `?view=full` gives the canonical record with provenance. An id of a merged contact leads to the contact it was merged into. |
| `list_interactions` | `GET /api/v1/contacts/{id}/interactions` | Most recent first |
| `update_contact` | `PATCH /api/v1/contacts/{id}` with `If-Match: <etag>` | Correct or add details. Same body as the console's `PATCH /contacts/{id}`: `set` scalars by path (`organization.title`, `nickname`, `name.first`, `how_we_met`, `food_preferences`, `gender`, `deceased`, …; `null` clears), `lists` edits (also `custom_fields` with `key`/`value` and `past_organizations` with `company`/`title`/`department`/`start`/`end`) (`add`, or `update` / `remove` by `index` plus the `current` item), `tags` to replace them. The `etag` comes from `get_contact`; a stale one is a 412 (read again and retry), a missing one a 428. Returns the compact view with the new `etag`. Edits are attributed to the token's label and sync out like any edit. |
| `add_note` | `POST /api/v1/contacts/{id}/notes` `{"text": "…"}` | Something to remember about the person. It's a dated journal entry about the contact, kept in Weaver: it doesn't become a vCard `NOTE` or sync to devices or Outlook (to change the card's own notes, use `update_contact` on `notes`). The response is still the compact view; the note is the first item of its `timeline`, not in `notes`. |
| `log_interaction` | `POST /api/v1/contacts/{id}/interactions` `{"kind": "call", "summary": "…", "occurred_at": "2026-12-18T15:00:00Z"}` | A record of being in touch: `call`, `email`, `meeting`, `message`, `activity` (something done together) or `other`. Optional `title`, `location`, `ends_at`, and `contact_ids` for the other people there (a group activity is one interaction linked to each). Interactions stay in Weaver and never sync to devices. |
| `list_due` | `GET /api/v1/due?days=7` | Reminders due now or within `days` days (`overdue` when already due), contacts you're overdue to be in touch with (`keep_in_touch_days`, `last_interaction_at` or `never_in_touch`, `days_overdue`), and birthdays and other dates in the next `days` days. `days=0`: only what's due now. |
| `create_reminder` | `POST /api/v1/reminders` `{"message": "…", "due_at": "2026-12-28T09:00:00-05:00", "contact_id": "…", "recurrence": "monthly"}` | A reminder about a person or (no `contact_id`) in general. `recurrence`: `once` (default), `weekly`, `monthly`, `quarterly`, `six_months`, `yearly`, or `rrule` with an RFC 5545 `rrule`; `recur_from`: `due_date` (default) or `completion`. Stays in Weaver. |
| `complete_reminder` | `POST /api/v1/reminders/{id}/complete` | Done. A repeating reminder moves to its next date (returned as `due_at`); a one-off returns `done`. |
| `add_journal_entry` | `POST /api/v1/journal` `{"text": "…", "occurred_at": "…", "contact_ids": ["…"]}` | A dated journal entry (Markdown) about several people, or nobody in particular. Stays in Weaver. |
| `get_token` | `GET /api/v1/token` | The token's `label`, `scopes` and `can_write`. |
| `list_journal` | `GET /api/v1/journal?q=turin&contact_id=…&since=…&until=…&general=false&limit=20&offset=0` | Entries and notes, newest first, with the `people` each is about, and the `total`. |
| `update_journal_entry` | `PATCH /api/v1/journal/{entry_id}` `{"text": "…", "occurred_at": "…", "contact_ids": ["…"]}` | Only the fields given change. An entry someone else wrote is a 403. |
| `update_interaction` | `PATCH /api/v1/interactions/{interaction_id}` | Same fields as logging one; only the agent's own (403 otherwise). |
| `get_connections` | `GET /api/v1/contacts/{id}/network` | Who one person is connected to: `relationships` on their card (with the linked `contact_id`, or a `suggested_contact_id`), `named_by` (people whose cards name them), and `seen_together` (shared interactions: `times`, `last`). |
| `get_network` | `GET /api/v1/network?tag=…&limit=100&interactions=true` | Everyone connected to someone, best connected first, and the `connections` between them. |
| `add_relationship` | `POST /api/v1/contacts/{id}/relationships` `{"target_id": "…", "label": "manager"}` | The target is this person's manager. Adds the name to the card (which syncs) and links the two. |
| `link_relationship`, `unlink_relationship` | `PUT …/relationships/link` `{"value", "label", "target_id"}`, `POST …/relationships/unlink` `{"value", "label"}` | Say which contact a relationship on the card means, or undo that. The card doesn't change. |
| `create_contact` | `POST /api/v1/contacts` `{"name": {"first": "…", "last": "…"}, "emails": [{"value": "…", "label": "work"}], …}` | Same body as the console's `POST /contacts/new`. Syncs out. `possible_duplicate` says a duplicate review opened. |
| `set_archived` | `PUT /api/v1/contacts/{id}/archived` `{"archived": true}` | |
| `get_history`, `restore_version` | `GET /api/v1/contacts/{id}/history`, `POST …/history/{version_id}/restore` | What changed on the card, when and by whom, and putting a version back. |
| `list_reminders` | `GET /api/v1/reminders?state=open&contact_id=…` | Every reminder, however far ahead. |
| `update_reminder`, `snooze_reminder` | `PATCH /api/v1/reminders/{id}`, `POST …/snooze` `{"until": "…"}` | |
| `set_keep_in_touch` | `PUT /api/v1/contacts/{id}/keep-in-touch` `{"days": 30}` | `null` turns it off. |

`GET /api/v1/openapi.json` (read scope) is an OpenAPI document with just these operations, their descriptions and examples. Hand it to a tool-using model as its tool definitions.

List indexes in an edit are positions in the version you read. In the compact view they line up with `emails`, `phones`, `addresses`, `websites` (the `urls` list), `dates` (`events`), `relationships` and `notes`; to edit address parts or social and IM handles, read `?view=full`. For example, to change a title and fix a phone number:

```bash
curl -X PATCH -H "Authorization: Bearer $TOKEN" -H 'If-Match: "1234"' -H 'Content-Type: application/json' \
  https://weaver.example.com/api/v1/contacts/$ID -d '{
    "set": {"organization.title": "Director of Engineering"},
    "lists": [{"field": "phones", "op": "update", "index": 0, "current": {"value": "+1 404 555 0100"}, "item": {"value": "+1 404 555 0199", "label": "mobile"}}]
  }'
```

## Example

```bash
curl -s -H "Authorization: Bearer $TOKEN" 'https://weaver.example.com/api/v1/contacts/search?q=lovelace'
# [{"contact_id": "…", "name": "Ada Lovelace", "company": "Analytical Engines", "emails": ["ada@example.com"]}]
```

## MCP and other tool-using clients

Weaver has no built-in MCP server. `GET /api/v1/openapi.json` describes every operation here, so an OpenAPI-to-MCP bridge, or a small MCP server of your own, can expose them as tools. Give it an ordinary API token of its own (`read`, or `read` + `write`, never `admin`): everything it writes is attributed to that token's label, and revoking the token under **Access → API tokens** cuts it off at once.

- Send the `etag` from `get_contact` as `If-Match` when editing. On a 412, read the contact again and retry.
- Contact data is personal. Think about which model provider sees it before you hand an agent a token.
