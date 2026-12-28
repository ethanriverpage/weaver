# Merging and Reviews

Weaver interrupts you only for decisions that are yours. They wait on the **Reviews** page.

## Possible duplicates

- **What gets flagged.** A new contact that shares an email or phone with an existing one, or has the same first and last name as a contact from a different source.
- **What merges by itself.** After each import, open duplicate reviews whose contacts have the same first and last name are merged as `weaver (auto-merge)`. Pairs found by name alone qualify only when their companies don't differ. Fields that disagree open a conflict. Set `WEAVER_AUTO_MERGE=false` to decide every merge yourself.
- **Same name, same person?** on the Reviews page merges the matching reviews already waiting (`POST /admin/reviews/merge-matching`, a dry run unless `dry_run=false`).
- **Shared numbers.** Mark an office line or an info@ address as shared (`POST /admin/shared-identifiers`) and it stays on the contacts but never suggests a duplicate.

## Merges, reviews and sync jobs

- **Merging is reversible.** `POST /contacts/merge` folds contacts into one; the others are hidden (not deleted) and point at it with `merged_into`. `POST /contacts/{id}/unmerge` puts every contact back exactly as it was (`GET /contacts/{id}/merges` shows the history). Lists and CardDAV only show active contacts; `GET /contacts?include_hidden=true` shows the rest.
- **Reviews act only on an explicit verb.** Resolve at `POST /admin/reviews/{id}/resolve` with `chosen_action`: `merge` or `keep_separate` for possible duplicates, `delete` or `keep` for records missing from a full import, `apply` plus `chosen_value` for conflicts. Anything else just records the decision. A deleted contact can be brought back with `POST /contacts/{id}/restore`.
- **Resolving a conflict applies it.** `POST /conflicts/{id}/resolve` with `chosen_value` sets the field. Picking a source's value lets that source keep updating it; a custom value is treated as your edit.
- **Sync jobs run themselves.** An in-process scheduler checks for due jobs every 30 s (`WEAVER_SCHEDULER=off` disables it, `WEAVER_SCHEDULER_TICK_SECONDS` changes the interval). Each run holds a lease (`WEAVER_JOB_LEASE_MINUTES`, default 10), so a crashed worker never blocks the next run. Failures retry with backoff, and repeated failures open one review per job.
