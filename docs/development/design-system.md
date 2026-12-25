# Web design system

The web app uses a "sticker book" design: crisp outlined, rounded cards and pill controls on a
sky-wash canvas, with bright colors reserved for small, meaningful accents. It adapts the palette
and component language of the
[Slush](https://styles.refero.design/style/8b6b547f-a357-4f1b-9842-4579c62dd42b) reference without
copying its layouts or typography scale.

Everything lives in two stylesheets with no build step:

- `web/static/app.css`: tokens, base elements, shell, navigation, and shared components.
- `web/static/operational.css`: what the pages are made of, such as results, deals, one item,
  receipts, price charts, forms, and long lists.

A page names its style sheets with `asset()`, which adds a mark that changes with the file. Browsers
fetch a changed file at once and keep it otherwise.

## Tokens

Define colors once on `:root` and reference them by role. Older rules use legacy aliases
(`--surface`, `--tint`, `--danger`, …) that map onto the tokens below.

| Group | Tokens | Use |
| --- | --- | --- |
| Surfaces | `--canvas`, `--paper`, `--paper-2`, `--field`, `--deep` | Page, cards, inset panels, form controls, code blocks |
| Text and lines | `--ink`, `--ink-2`, `--muted`, `--line`, `--line-soft` | Body text, outlines, row separators |
| Brand accents | `--yellow`, `--mint`, `--lavender`, `--orange`, `--violet`, `--sky-deep` | Active navigation, price tags, nav dots, hover |
| Text and edges on fills | `--on-ink`, `--on-accent`, `--accent-edge` | Text on ink-filled controls, text on bright fills, outline of bright fills |
| Profit / confirmed | `--profit-ink`, `--profit-soft`, `--profit-edge` | Realized results, confirmed categories |
| Loss / attention | `--loss-ink`, `--loss-soft` | Losses, incomplete reconciliation, errors |
| Provisional | `--provisional-ink`, `--provisional-soft` | Recorded-but-not-final profit, estimates |
| Warning | `--warning-ink`, `--warning-soft` | Cautions, missing evidence |
| Unknown | `--unknown-ink`, `--unknown-soft` | Values that are not known |
| Shape | `--radius` (22px), `--radius-sm`, `--radius-xs`, `--pill`, `--stroke` (1.5px) | Cards, controls, outlines |

### Financial meaning

Financial state is never carried by color alone; every state also has a text label.

- **Realized** profit uses the profit tokens and appears only when every cost of the sale is
  confirmed and nothing about the cost of the item is unknown.
- **Provisional** (recorded but incomplete) uses the provisional tokens and says *provisional*, or
  "at most" in a table. A loss or a break-even price that still lacks a cost says "at least", and a
  result that can still move both ways says "so far". `sales/bounds.py` decides which it is, and the
  filters `limited`, `limited_amount`, and `limited_share` write it.
- **Unknown** values use `.unknown-value`: a dashed chip reading *Unknown* or *Unavailable*, so an
  unknown never looks like `USD 0.00`.
- A sum is headed by its kind of result. Realized and provisional results are never added up.
- Lifecycle badges (`acquired`, `listed`, `sold`, `archived`) use neutral or brand fills that do not
  overlap the profit and loss colors.

## Typography

The CSP has no `font-src`, so no web fonts are downloaded or bundled. Stacks use installed system
fonts:

- `--font-display`: `ui-rounded` (SF Pro Rounded on Apple devices), then the system UI font at
  weight 900, for page titles and headline numbers.
- `--font-body`: Inter when installed, then the system UI font, for operational content.
- `--font-mono`: Q-numbers and code.

Financial figures use `font-variant-numeric: tabular-nums`. Display sizes are capped so dense tables
and accounting forms stay at body size.

## Components

| Class | Purpose |
| --- | --- |
| `.panel` | Outlined card |
| `.figures` | The few figures that a page opens with, from edge to edge of their panel, with a line of explanation each |
| `.item-header`, `.item-tabs` | What the page is about, its state, and the pages that belong to it |
| `.to-do`, `.next-step` | What waits for the owner, as a sentence with one action |
| `.receipt` | How an amount came together, line by line, with the result last |
| `.ladder` | Every price that matters, from the lowest to the highest, with what it would leave |
| `.price-strip`, `.month-chart` | The two charts, see below |
| `.badge` | Pill status sticker; modifier classes match lifecycle and reconciliation states |
| `.q-chip` | Inventory-sticker label for Q- and S-numbers |
| `.button`, `.button.secondary`, `.button.accent`, `.button.small` | Pill buttons; `.small` applies only to fine pointers |
| `.deal-price`, `.asking` | Price-tag treatment for source asking prices |
| `.recon-grid` / `.recon-card` | Per-category reconciliation checklist |
| `.unknown-value` | Dashed chip for unknown amounts |
| `.table-wrap` | A wide table that scrolls inside its own focusable region, with the first column pinned |
| `.table-rows` | A list whose rows become blocks on a phone; each cell needs a `data-label` |
| `.form`, `.field`, `.field-row` | Forms with a hint under each field, written with the macros in `partials/forms.html` |
| `.empty` | A dashed state for a list without entries. It says what belongs there and how to add it |
| `.demo-note` | The line above every page that shows a [demo](../guides/demo.md) |

### Charts

Both charts are inline SVG that the server draws (`web/price_chart.py`, `web/month_chart.py`), so
they work without a script:

- One accent color and neutral tones. Provisional parts are hollow and dashed instead of having a
  color of their own.
- One axis, a few labels, and reference lines that end in their name and amount.
- Every mark has a `<title>`, and the same numbers stand in a table or list beside the chart.

## Words and forms

- The words on a page are the ones in the guides. A button says exactly what happens, and the
  confirmation uses the same words: **Save purchase costs**, then "Purchase costs saved."
- Sentence case and full words: "prices you found" instead of "comps", and "Marketplace fees"
  instead of `marketplace_fee`.
- Amounts read `USD 1,234.56`, a loss says so in words, and dates are `2026-12-22`. Filters in
  `web/context.py` do this. `unbroken` keeps an amount or a date on one line.
- An accepted form redirects to `#content`, so the confirmation is the first thing on the screen. A
  refused one comes back with what was typed. The page opens at that form, and what is wrong and how
  to correct it stands right beside it (`f.problem()`, `refusals()` in `web/item_page.py`).
- A form that creates something carries a one-time `form_token()`. Sending the same values twice
  creates one record. Other values are a new entry, because browsers bring back a page with its form
  filled in.
- A form that changes something stored says what it was opened with (`f.opened()`, `web/edits.py`).
  When another page has changed the record since, it is refused and shows both versions: a page may
  stay open for days, and saving it must not put old values back unnoticed.

## Accessibility and responsiveness

- Focus is a 3px `--focus` outline on every interactive element.
- Below 900px the navigation becomes a wrapped four-column grid; touch layouts use 44px controls and
  16px form text. Dense tables scroll inside focusable regions with a pinned first column.
- `prefers-reduced-motion: reduce` disables transitions.
- Pages contain no inline styles and no scripts, which the CSP and tests enforce. The page with the
  listing text is the only exception: `listing.js` copies the text to the clipboard and counts its
  characters. Without it, the text can still be selected and copied by hand.

Several minified rules in `app.css` are asserted verbatim by `tests/test_web_mobile.py` (the
phone/touch media block, table scrolling, overflow wrapping, and navigation grid). Keep their exact
text when editing them.

## Known gaps

- The results of an eBay search have no photos, because the CSP allows only images from Flipper
  itself.
- Bundling an open-source display font would require adding `font-src 'self'` to the CSP.
- There is a single light theme. Every color is a token on `:root`, so a dark variant needs only an
  alternate token block (a dark draft was explored during the redesign and set aside).
