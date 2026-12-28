# Design Decisions

The main choices behind Weaver, and what they cost.

## Raw Data Beats Tidy Data

**Decision:** Weaver keeps every source's original data next to the normalized contact.

**Rationale:**

- Each source gets its own format back, with custom labels and unknown fields intact
- Any value can be traced to where it came from
- A better parser can go back to the original later

**Trade-offs:** The database is larger than the contacts alone need.

## A Hub, Not a Mesh

**Decision:** Every address book syncs with Weaver, never with another address book.

**Rationale:**

- One place decides what's current, detects conflicts and keeps the history
- A new kind of source needs one connector, not one per pair

**Trade-offs:** A change takes two syncs to get from one address book to another.

## Preview Once, Then Automatic

**Decision:** A connection shows its changes before it's turned on. After that, changes and deletions sync without asking.

**Rationale:**

- The first sync is where surprises happen
- Approving every change afterwards teaches people to click through

**Safeguards:** A run that would change too much stops and asks. Every change is in the history and can be undone.

## Your Edit Wins

**Decision:** A source can't overwrite a value you set in Weaver, or bring back one you removed.

**Trade-offs:** When a source changes a field you edited, you get a conflict to settle.

## Nothing Is Overwritten Blindly

**Decision:** Every write to another system is conditional on the version Weaver last read.

**Rationale:** If somebody edited the contact there in the meantime, Weaver merges the edit instead of losing it.

## Merges Are Reversible

**Decision:** Merged contacts are hidden, not deleted, and unmerging gives each one back.

**Rationale:** This is what makes it reasonable to merge same-name duplicates automatically.

## Relationship Notes Stay Home

**Decision:** Interactions, journal entries, reminders, keep in touch, relationship links and the archive are never synced. Profile fields such as gender, past jobs and how you met are.

**Rationale:** What you write about people is more private than their phone numbers, and other address books have nowhere to put it.

## Its Own CardDAV Server

**Decision:** CardDAV is implemented in Weaver, not by a separate server.

**Rationale:** Apple devices get vCard 3.0 in Apple's dialect and others get vCard 4.0 from the same contact, and a device's edit goes through the same merge as any other source.

## Outlook Through Microsoft Graph

**Decision:** Outlook syncs over Microsoft Graph.

**Rationale:** Outlook doesn't speak CardDAV.

## One Operator

**Decision:** Weaver has one operator and no user management.

**Trade-offs:** Not suited to a team or a shared family address book. Several people can each run their own.
