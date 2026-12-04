# Studio CSS modules

The Studio-family pages (`/app`, `/company/:ticker`, `/answer`, `/graph`,
`/compare`, `/provenance`) used to share one 5,600-line `styles.css`. A bad
edit anywhere in it could break every page, and every page downloaded every
rule. Each page now links only the modules it uses.

> **Design rules:** every module follows the UI rules in `/DESIGN.md`. No eyebrow, kicker or pill label above a heading; mono uppercase is for data only.

## Modules, in cascade order

| # | File | Owns | Pages |
|---|------|------|-------|
| 1 | `tokens.css` | `:root` / `[data-theme]` custom properties, light and dark | all |
| 2 | `base.css` | reset, element defaults, a11y helpers, **every `@keyframes`** | all |
| 3 | `components.css` | topbar, buttons, form controls, chips, panels, toasts, palette, drawer, tabs, citation chips, maths | all |
| 4 | `shell.css` | `.app` grid, workspace columns, splitters, mobile nav | all |
| 5 | `graph.css` | graph canvas, toolbar, inspector, side panel, entity search | studio, answer, graph, compare, provenance |
| 6 | `history.css` | left sidebar: chat history, search, spaces, `⋯` menu | studio |
| 7 | `chat.css` | composer, messages, thinking, verdicts, prose, sources, provenance rows | studio, answer, compare, provenance |
| 8 | `company.css` | company hero, price, fundamentals, technicals, news, filings, peer/compare tables | company, compare |
| 9 | `theme.css` | the landing-page design layer that restyles shared components | all |

`runDetails.css` (one level up) is separate and still loaded after these.

## Rules for editing

1. **Keep the order.** Every page links its modules in the order above, and
   `ui/fingraph/server.py::STUDIO_CSS_MODULES` is the one list of that order.
   `tests/test_studio_css_modules.py` fails if a page breaks it.
2. **`theme.css` loads last on purpose.** It restyles generic components
   (`.btn`, `.panel`, `.input:focus`, …) over every feature file. A generic
   restyle belongs there, not in `components.css`, or a feature file will beat it.
3. **Put a rule in the module of the class it styles.** A rule that only makes
   sense inside one feature (`.history__…`, `.g-node`, `.msg__…`) goes in that
   feature's file. A rule that spans features (`.panel, .history, .chat`) goes
   in `components.css` or `theme.css`, so every page that needs it has it.
4. **`@keyframes` live in `base.css` only.** Two names (`spin`, `toast-in`) are
   defined twice, and the later one wins, exactly as before.
5. **No `@import`.** Pages link modules directly, so the browser fetches them in
   parallel. An `@import` chain would serialise them.
6. **New module?** Add it to `STUDIO_CSS_MODULES` in the right position, link
   it from the pages that need it, and add a row here. The server serves only
   allow-listed names.
7. **A new page** links at least `tokens`, `base`, `components`, `shell` and
   `theme`, plus the features whose markup it renders.

## How the split was verified

The split was generated mechanically from the old file. Rules keep their
relative order inside each module. Every pair of rules whose relative order
changed was checked for an element both could style with conflicting
declarations at equal specificity. Each pair left after that was checked by
hand against the markup and turned out to be two containers that never nest.

Every page was then rendered in headless Chromium against the old and new CSS:
desktop dark, desktop light and phone, plus the Studio with its graph panel,
search and chat menu open. The computed style of every element and pseudo-element
was identical. A control run with `theme.css` emptied showed about 32,000
differences, so the comparison does detect changes.
