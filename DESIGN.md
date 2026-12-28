---
name: Weaver
description: The PageTek design language, put to work as a contact hub console
colors:
  bg: "#0c0c0c"
  panel: "#141414"
  panel-strong: "#191919"
  field: "#101010"
  inset: "#0e0e0e"
  text: "#f5f5f5"
  muted: "#b8b4ad"
  line: "#2b2b2b"
  line-strong: "#555"
  field-line: "#6c6a66"
  red: "#f19094"
  green: "#81be94"
  blue: "#73c3f3"
  yellow: "#f2df9c"
  on-accent: "#111"
  primary-hover: "#ddd"
  source-apple: "#cfd3da"
  source-google: "#f4a261"
  source-microsoft: "#73c3f3"
  source-weaver: "#bba7f7"
  source-agent: "#f29ad2"
  source-device: "#5fd3c2"
  source-calendar: "#c9d66b"
  light-bg: "#f4f3ef"
  light-panel: "#ffffff"
  light-panel-strong: "#efede8"
  light-field: "#ffffff"
  light-inset: "#f7f6f3"
  light-text: "#161616"
  light-muted: "#57534d"
  light-line: "#d6d3cc"
  light-line-strong: "#8f8a82"
  light-field-line: "#87827a"
  light-red: "#b3261e"
  light-green: "#1d6a39"
  light-blue: "#0a5a8c"
  light-yellow: "#765600"
  light-on-accent: "#ffffff"
  light-primary-hover: "#333"
  light-source-apple: "#4d525b"
  light-source-google: "#964700"
  light-source-microsoft: "#0a5a8c"
  light-source-weaver: "#5a3db3"
  light-source-agent: "#9c2170"
  light-source-device: "#0b625b"
  light-source-calendar: "#5a6200"
typography:
  display:
    fontFamily: "Barlow Condensed, Arial Narrow, Arial, sans-serif"
    fontSize: "clamp(2rem, 3vw, 2.5rem)"
    fontWeight: 700
    lineHeight: 0.95
  stat:
    fontFamily: "Barlow Condensed, sans-serif"
    fontSize: "3rem"
    fontWeight: 400
    lineHeight: 1
  title:
    fontFamily: "Barlow Condensed, Arial Narrow, Arial, sans-serif"
    fontSize: "1.25rem"
    fontWeight: 700
    letterSpacing: "0.02em"
  body:
    fontFamily: "Helvetica Neue, Helvetica, Arial, sans-serif"
    fontSize: "1rem"
    fontWeight: 400
  prose:
    fontFamily: "Source Serif 4, Georgia, serif"
    fontSize: "1rem"
    fontWeight: 400
    lineHeight: 1.65
  label:
    fontFamily: "Helvetica Neue, Helvetica, Arial, sans-serif"
    fontSize: "0.72rem"
    fontWeight: 400
    letterSpacing: "0.28em"
  button:
    fontFamily: "Helvetica Neue, Helvetica, Arial, sans-serif"
    fontSize: "1rem"
    fontWeight: 400
    letterSpacing: "0.2em"
  button-small:
    fontFamily: "Helvetica Neue, Helvetica, Arial, sans-serif"
    fontSize: "0.72rem"
    fontWeight: 400
    letterSpacing: "0.14em"
rounded:
  none: "0"
  circle: "50%"
  pill: "999px"
spacing:
  xs: "0.35rem"
  sm: "0.5rem"
  md: "0.75rem"
  lg: "1rem"
  panel: "1.25rem"
  stack: "1.5rem"
  page: "2rem"
components:
  button:
    textColor: "{colors.text}"
    typography: "{typography.button}"
    rounded: "{rounded.none}"
    padding: "0.9rem 1rem"
  button-small:
    textColor: "{colors.text}"
    typography: "{typography.button-small}"
    rounded: "{rounded.none}"
    padding: "0.45rem 0.75rem"
  button-primary:
    backgroundColor: "{colors.text}"
    textColor: "{colors.bg}"
    rounded: "{rounded.none}"
  button-primary-hover:
    backgroundColor: "{colors.primary-hover}"
    textColor: "{colors.bg}"
  button-danger:
    textColor: "{colors.red}"
    rounded: "{rounded.none}"
  button-link:
    textColor: "{colors.blue}"
    padding: "0 0.25rem"
  icon-button-small:
    textColor: "{colors.text}"
    rounded: "{rounded.none}"
    size: "2rem"
    padding: "0"
  icon-button:
    textColor: "{colors.text}"
    rounded: "{rounded.none}"
    size: "2.75rem"
    padding: "0"
  panel:
    backgroundColor: "{colors.panel}"
    textColor: "{colors.text}"
    rounded: "{rounded.none}"
    padding: "1.25rem"
  input:
    backgroundColor: "{colors.field}"
    textColor: "{colors.text}"
    rounded: "{rounded.none}"
    padding: "0.7rem 0.85rem"
  badge:
    textColor: "{colors.text}"
    rounded: "{rounded.none}"
    padding: "0.45rem 0.65rem"
  source-chip:
    textColor: "{colors.source-microsoft}"
    rounded: "{rounded.none}"
    padding: "0.15rem 0.45rem"
  nav-link:
    textColor: "{colors.muted}"
    padding: "0.75rem 0.9rem"
  nav-link-active:
    backgroundColor: "{colors.panel}"
    textColor: "{colors.text}"
  nav-count:
    backgroundColor: "{colors.red}"
    textColor: "{colors.on-accent}"
    rounded: "{rounded.pill}"
    padding: "0.1rem 0.45rem"
  avatar:
    backgroundColor: "{colors.panel-strong}"
    textColor: "{colors.muted}"
    rounded: "{rounded.circle}"
    size: "2.6rem"
  toast:
    backgroundColor: "{colors.panel-strong}"
    textColor: "{colors.text}"
    rounded: "{rounded.none}"
    padding: "0.8rem 1rem"
---

# Design System: Weaver

## 1. Overview

**Creative North Star: "PageTek, Put to Work"**

Weaver wears the design language of its parent brand, [PageTek](https://pagetek.dev): heavy condensed capitals, serif prose, widely spaced labels, square corners, hairline rules, and three threads of red, green and blue. PageTek uses that language to make a statement. Weaver uses it to run a tool, so the volume drops: headings are smaller, motion only explains what a change did, and color appears only when it means something.

The result is direct and exact. Structure comes from thin lines and alignment, never from decoration. Where something came from is told in small, colored source labels, kept to the places where it decides something: reviews, conflicts, sync and a contact's Sources panel. The console has a dark theme (the default) and a light one with equal standing; it follows the system unless the owner pins one.

It rejects four looks by name: the sales CRM, the generic SaaS dashboard, the social network and the bare admin panel.

**Key Characteristics:**
- Square, outlined and flat.
- Three typefaces, each with one job: condensed for headings, Helvetica for data and controls, serif for explanation.
- Neutral surfaces; color reserved for state, links and sources.
- Icons for familiar actions, words for consequences.
- Two themes, both held to WCAG AA by a test.

## 2. Colors

Near-black or warm paper, with three muted signal colors inherited from PageTek and a separate set that identifies sources. Values below live in the frontmatter; each has a `light-` counterpart. In CSS both themes use the same variable name (`--red`, `--panel`), so components never choose a theme.

### Primary
- **Thread Blue** (`blue`): links, inline text actions, focus outlines, selected choices, and the informational tone.

### Secondary
- **Thread Red** (`red`): conflicts, failures, overdue items, destructive actions, and the count of open reviews.

### Tertiary
- **Thread Green** (`green`): success, healthy connections, values that match, and secrets shown once.
- **Notice Straw** (`yellow`): warnings and notices that need attention but aren't failures. It also marks you in the network graph. Weaver's own addition; PageTek has no yellow.

### Neutral
- **Ground** (`bg`): the page.
- **Panel** (`panel`): content boxes and the current nav item.
- **Raised Panel** (`panel-strong`): menus, tooltips, toasts and avatars.
- **Field** (`field`) and **Inset** (`inset`): inputs, and wells for raw payloads, images and the graph.
- **Ink** (`text`): text, and the fill of the primary button.
- **Quiet Ink** (`muted`): labels and explanatory prose.
- **Hairline** (`line`) and **Strong Hairline** (`line-strong`): borders and dividers, and borders on hover.
- **Field Edge** (`field-line`): the border of inputs, so an empty field is easy to find.

### Source colors
One color per source family, used wherever that source is named: Apple silver, Google amber, Microsoft blue, Weaver violet, agent pink, device teal, calendar lime. A source badge uses its color for the text, at 50% for the border and at 9% for the fill.

### Relationship to PageTek
Weaver's current values are canonical here. PageTek's are the parent brand's and are listed for reference only: black `#0E0D0B`, white `#F0EDE8`, red `#F19094`, green `#01BE94`, blue `#73C4F3`. Don't swap them in.

### Named Rules
**The Signal Rule.** Red, green, blue and yellow always report something: a state, a link, a source. If removing the color loses no information, remove it. The three-thread mark is the only decoration allowed to use them.

**The Token Rule.** No literal colors below the theme blocks in `frontend/src/styles.css`. Add a token to all three theme blocks instead. `theme.test.ts` fails otherwise.

**The Source Lock Rule.** Source colors identify sources and nothing else. Never use them for tags, charts or categories.

## 3. Typography

**Display Font:** Barlow Condensed (with Arial Narrow, Arial)
**Body Font:** Helvetica Neue (with Helvetica, Arial)
**Prose Font:** Source Serif 4 (with Georgia)

**Character:** Condensed capitals give the page its authority, plain Helvetica carries the facts, and the serif is Weaver talking to you. The contrast between them does the work that color and boxes do elsewhere.

### Hierarchy
- **Display** (700, `clamp(2rem, 3vw, 2.5rem)`, 0.95, capitals): the page title. One per page, fixed at 2rem below 1100px.
- **Stat** (400, 3rem, 1): the counts on Overview and Import.
- **Title** (700, 1.25rem, capitals): panel headings, always an `h2` under the page's `h1`.
- **Body** (400, 1rem): names, values, tables and inputs. Bold marks the subject of a row.
- **Prose** (400, 1rem, 1.65, serif, muted): secondary lines, short notes and the text behind a ?. Cap at 70ch.
- **Label** (400, 0.68 to 0.72rem, 0.18 to 0.28em tracking, capitals, muted): eyebrows, column headings and field names.
- **Button** (400, 1rem at 0.2em, or 0.72rem at 0.14em when small, capitals): button text.

### Named Rules
**The Say It Once Rule.** No sentence under a page title, and no paragraph that describes a panel. If a label, a button or the layout can say it, let it. What's left is either a fact about this record (it stays, in one line) or an explanation (it goes behind a ? in two or three short sentences). Requirements and warnings that block the next step always stay visible.

**The Three Voices Rule.** Condensed names the place, Helvetica states the fact, serif explains it. Never set a button in the condensed face or a contact's value in the serif.

**The Quiet Capitals Rule.** Tracked capitals are a PageTek signature and stay, but only for short labels of one to three words. Sentences, names, tags and anything the owner typed keep their own case.

## 4. Elevation

Weaver is flat. Panels sit on the page and are separated by a one-pixel hairline and a small step in tone. Only things that float above the page cast a shadow: popovers, dialogs and toasts.

### Shadow Vocabulary
- **Floating, dark** (`box-shadow: 0 20px 60px rgba(0, 0, 0, 0.35)`): popovers, dialogs, toasts.
- **Floating, light** (`box-shadow: 0 12px 40px rgba(40, 35, 25, 0.12)`): the same, in the light theme.

### Named Rules
**The Flat Panel Rule.** If it scrolls with the page, it has no shadow. If it covers the page, it has one.

## 5. Motion

Motion answers "what just happened?" and then stops. Everything eases out (`--ease`, an ease-out quint), and nothing takes longer than a quarter of a second except the one highlight.

- **Controls** ease between states in 120ms (`--quick`): color, border and fill only.
- **What appears** (popovers, the text behind a ?, a form opening in place, a failure) fades in over 4px in 180ms (`--move`). Dialogs and toasts rise 10px. What closes just goes.
- **Lists** that gain or lose an item slide the others from where they were (`lib/motion.tsx`), so finishing a reminder or settling a review shows what moved up. Changing a filter or a page doesn't animate.
- **A saved value** lights up green once, for 1.4 seconds, in the row where it was saved.
- **Work in progress** is the only thing that loops: the sync icon turns while a sync runs.
- **Loading** text waits 0.2 seconds, so quick answers don't flash it.

### Named Rules
**The Explain or Cut Rule.** Every movement says where something came from, where it went or that it saved. If removing it loses nothing, remove it. Only opacity, transform and color ever animate, and all of it is off under `prefers-reduced-motion`.

## 6. Components

Controls are square, outlined and quiet until needed. Hover strengthens a border and pressing darkens the fill; nothing moves, grows or glows. Keyboard focus is always a 2px Thread Blue outline, offset by 2px.

### Buttons
- **Shape:** square (0 radius), one-pixel border, transparent fill.
- **Default:** full size for the main action of a form; small for panel headers and rows.
- **Primary:** filled with Ink, text in Ground, so it inverts with the theme. One per group.
- **Danger:** Thread Red text with a softened red border. Never filled.
- **Link:** blue sentence-case text with no border, for small inline actions such as Edit.
- **Hover / Disabled:** the border moves to Strong Hairline; disabled drops to 50% opacity.

### Icon buttons
The way to keep a screen from becoming a wall of capitals.
- **Sizes:** 2.75rem (44px) in page headers; 2rem (32px) with a 1rem icon in panel headers and rows. The quiet variant, for actions on one row, has no border until hover.
- **Style:** a square holding a line icon: 24-unit grid, 1.7 stroke, round caps and joins, current text color, no fill. All icons live in `frontend/src/components/Icon.tsx`.
- **Label:** always an accessible name and the same words in a tooltip on hover and focus.
- **Primary:** the same filled treatment as a primary button.
- **In use for:** add, edit, delete, remove, archive, download, copy, close, back, previous and next, pause and resume, sync now, zoom, and opening the full page behind an Overview panel.

**The Icon First Rule.** Icons are for actions; places to go are named, as plain links with the current one underlined (All contacts, Birthdays, Archived). If an action is familiar and repeated, use an icon button and drop the visible label. Keep words when the action is specific to Weaver (Mark as shared, This is me), when the choice has consequences the icon can't express (Merge, Turn on, Revoke, Restore), when it is the next step someone new has to find (Reconnect, Add a connection), when it is a page's one way to add something (New contact, New entry), and on the confirming button of any form or dialog. Never show an icon beside a label that says the same thing.

### Badges and chips
- **Badge:** outlined capitals for state, in one of five tones: neutral, info, success, warning, danger.
- **Source chip:** smaller, tinted with its source's color. For reviews, conflicts, connections and records, never beside each value of a contact.
- **Tag chip:** the owner's own words, in their own case, with a Strong Hairline border and no color.

### Panels
- **Style:** square, hairline border, Panel fill, 1.25rem padding, a condensed title on the left and actions on the right.
- **Attention:** the border turns to softened red when a panel needs a decision.
- **Inside:** separate items with hairlines. Never put a panel in a panel.

### Inputs / Fields
- **Style:** square, Field Edge border (3:1 against every surface), Field fill, 0.7rem by 0.85rem padding, with a small capital label above. Placeholders are Quiet Ink.
- **Focus:** a form that opens in place focuses its first field, and closing it returns to the button that opened it.
- **One form per thing:** a contact has one Edit button and one form with every field, laid out like the page it replaces, with Save and Cancel always in view. Empty fields appear only in the form.
- **Selection:** a chosen option takes a blue border; checkboxes use blue.
- **Errors:** a red-outlined box that says what failed. In a form it sits above the buttons and what was typed stays; on a page it offers Retry. A failed refresh keeps the older data on screen under it.
- **Leaving:** closing or leaving a form with something typed in it asks first.

### Tables and lists
- **Style:** hairlines between rows, no stripes, no outer frame. Names lead with a round 2.6rem avatar and a serif second line.
- **States:** an empty state is a short title and the button for the next step. Add a sentence only when the way to fill it isn't on the screen.
- **Long lists beside something else:** a side panel shows the first five, then See all opens the rest in a dialog that scrolls.
- **On phones:** rows of the main lists stack into list items, and a comparison reads field by field with a name above each value. Nothing scrolls sideways but the nav.

### Navigation
- **Desktop:** a 240px sticky sidebar of tracked capital links in Quiet Ink. The current and hovered items get a panel fill and hairline border.
- **Below 1100px:** the sidebar becomes a top bar with a horizontally scrolling row, and grids collapse to one column. The row scrolls to keep the current page in view.
- **Count:** open reviews appear in a red pill, the only filled color in the chrome.

- **Keyboard:** "/" goes to the search, and a skip link comes before the menu.

### Help
A 1rem line-drawn ? in Quiet Ink with a 24px target, right after the title, label or button it explains. Hover, focus or a tap opens a Raised Panel box of serif text, at most 21rem wide; Escape, a tap elsewhere or leaving closes it. Text only, never a link or a control. Most things need none: at most one per panel, plus one per field that isn't obvious.

### Dialogs and popovers
Raised, outlined and shadowed. Both close on Escape or a click outside. A dialog keeps Tab inside itself and gives focus back when it closes. Popovers answer a small question in place; dialogs are for a focused task that needs the rest of the page out of the way, or for a list too long for its panel. A dialog's title and close button stay put while it scrolls.

### Toasts
A Raised Panel box at the bottom right with a one-pixel outline in the softened color of its tone, and a bold word in that color (Done, Failed, Note) before the message. After something that can be taken back, such as a merge, the toast carries an Undo link and stays longer.

### Decisions
A review states the facts in one plain sentence ("Apple says Head of Surveys. You set Chief Cartographer."), then offers a button per answer that names its result ("Keep mine", "Use Apple's", "Merge 3 contacts"). Before anything is merged, one line says what it becomes and who stays separate. Record ids and internal names never appear.

### Setup
An empty Weaver shows numbered steps, not zeros, with one filled button on the next step. Anything that can't work yet says what it needs in place of the button.

### The Three Threads
Red, green and blue horizontal lines, 84px wide, 3px thick and 4px apart, above every page title. It is Weaver's version of PageTek's mark: PageTek sets three dashes in a row, Weaver stacks them like threads on a loom. Once per page, only there.

### Network graph
Contacts as blue-ringed circles, with photos where there are any, on an Inset well. You are the straw-colored node. Pointing at someone fades everyone else. Its 8px corner radius is the one exception to square corners.

## 7. Do's and Don'ts

### Do:
- **Do** use an icon button with a tooltip for familiar, repeated actions, and save words for consequences.
- **Do** name the source where it helps someone decide, and leave it out where they're only reading.
- **Do** keep corners square. Only avatars, status dots, the nav count, graph nodes and the graph's frame are rounded.
- **Do** separate content with one-pixel hairlines and space.
- **Do** check every new color in both themes at 4.5:1.
- **Do** pair every status color with a word.
- **Do** offer the next step in an empty state, as a button where there is one.

### Don't:
- **Don't** describe a page under its title, or explain a control that a better label would.
- **Don't** look like a sales CRM: no pipelines, lead scores or upsell banners.
- **Don't** look like a generic SaaS dashboard: no rounded cards, purple gradients, soft shadows or icon tiles.
- **Don't** look like a social network: no feeds, big avatars, engagement counts or nudges.
- **Don't** look like a bare admin panel: no unstyled Bootstrap or Django-admin tables.
- **Don't** put a colored stripe on one edge of a toast, panel, row or notice.
- **Don't** put a shadow on anything that scrolls with the page.
- **Don't** line up more than two text buttons in tracked capitals. Turn the familiar ones into icons.
- **Don't** animate for decoration, on page load, or to celebrate. PageTek's scroll reveals, film grain and stamped headings stay on PageTek.
- **Don't** use a literal color outside the theme blocks.
