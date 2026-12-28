# Product

## Register

product

## Users

Weaver's first user is its owner: a technical person running their own instance, who keeps one trusted copy of everyone they know. The second is the self-hoster who installs it from the README without help. They know what CardDAV and an API token are, but they don't know Weaver, so setup, first-run and empty screens have to make the next step obvious.

They open the console for short, purposeful visits: find or fix a contact, settle a conflict, check what a sync did, log a call, see who they're overdue to be in touch with. The rest of the time Weaver works unattended through phones, mailboxes and agents.

## Product Purpose

Weaver is a self-hosted contact hub. It pulls contacts from iCloud, Outlook, Google and files into one canonical copy, keeps every source's original details, and serves that copy back to devices, mailboxes and AI agents.

Success is trust. The owner can see where any value came from, what changed it and how to undo it, and is interrupted only for decisions that are really theirs.

## Brand Personality

Direct, exact, hard-working. Weaver carries the design language of its parent brand, [PageTek](https://pagetek.dev), whose own line is "Technology that works as hard as you do."

The voice is plain and specific. It says what happened, what it means and what to do next, in full sentences, without selling or cheering. The feeling to aim for is calm confidence: nothing is lost, and nothing happens behind your back.

## Anti-references

- **Sales CRM:** pipelines, lead scores, upsell banners. People are not deals.
- **Generic SaaS dashboard:** rounded cards, purple gradients, soft shadows, icon tiles.
- **Social network:** feeds, big avatars, engagement counts, nudges.
- **Bare admin panel:** unstyled Bootstrap or Django-admin tables with no point of view.

## Design Principles

1. **Show where it came from.** Every change names its author, and a contact's sources are one panel away. Where it doesn't help anyone decide, it stays out of the way.
2. **Interrupt only for decisions.** What can sync by itself does. What reaches the owner is a real choice, with the facts needed to make it.
3. **Make it reversible, and say so.** Preview before turning something on, undo after, and state plainly when something can't be undone.
4. **The screen explains itself.** Names, buttons and layout do the explaining. A page never describes itself, and a consequence worth knowing waits behind a ?.
5. **Assume nobody is there to help.** An empty or failed screen names what's missing and offers the next step.

## Accessibility & Inclusion

- WCAG AA contrast (4.5:1) for text in both the light and dark themes, enforced by `frontend/src/lib/theme.test.ts`.
- Full keyboard use with a visible focus outline.
- Color never carries meaning alone: a word, label or accessible name goes with it.
- Icon-only controls have an accessible name and a tooltip on hover and focus.
