# Webhooks

Weaver POSTs events to URLs you choose (n8n, Home Assistant, a script), set up under **Access → Webhooks** or `/admin/webhooks` (admin scope).

- **Events:** `contact.created`, `contact.updated`, `contact.deleted`, `contact.merged`, `interaction.logged`, `journal.created`, `reminder.due` and `review.opened`, or `*` for all (`GET /admin/webhooks/events`). An event is queued in the same database transaction as the change, so it exists exactly when the change was saved. A write that changes nothing sends nothing.
- **Payload:** `{"id", "event", "created_at", "data"}`, where `data` holds IDs and a short summary: a contact's name, an interaction's kind, title and time, a review's reason. It never includes notes, an interaction's summary or journal text. Fetch the rest with an API token.
- **Signature:** `X-Weaver-Signature: sha256=<hex>` is an HMAC-SHA256, under the webhook's secret, of `<X-Weaver-Timestamp>.<raw body>`. Check it, and reject old timestamps. The secret is shown once, when you create or rotate it. `X-Weaver-Event` and `X-Weaver-Delivery` name the event and the delivery.
- **Delivery:** any 2xx counts as delivered. Anything else, a timeout or a redirect (never followed) is retried with exponential backoff (30 s, 1 min, 2 min … up to 6 h, 8 attempts). After `WEAVER_WEBHOOK_DISABLE_AFTER` failed attempts in a row the webhook turns itself off and opens a review. Events stop being queued for it while it's off, and those already queued go out when you turn it back on.
- **Test and redeliver:** **Send a test** posts a `ping` now. The delivery history (30 days) can redeliver any event; a redelivery keeps the event's `id`, so receivers can deduplicate.
- **Addresses:** the URL must be http(s) with no credentials in it. Its host must resolve only to public addresses unless it's in `WEAVER_WEBHOOK_ALLOWLIST`. This is checked when you save the webhook and again before each send.
