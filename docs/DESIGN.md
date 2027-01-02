# DESIGN.md — pkport

## 1. Objective

Every pkport surface should read as a tool made by someone who lives in a terminal: black
surfaces, one cyan-blue accent, monospace used as an instrument rather than as decoration, and
nothing boxed that a hairline can separate. The quality bar is the public docs page — a page a
developer would screenshot for its layout, not for its copy.

## 2. Product Context

- **What the product does:** Finds the processes listening on dev-server ports and kills them, from
  an interactive terminal picker or from the CLI.
- **Who it's for:** A developer with six terminals open who wants port 3000 back, and a script
  author who needs `--json`, `--wait` and exit codes to branch on.
- **Adjacent brands (feel like these):** Charm (Wish/Gum docs and terminal UX), Craig Mod's essays
  (reading measure and hairline rhythm), Linear's changelog (dense, monospace, no chrome).
- **Distant brand (do not feel like this):** a SaaS marketing template — gradient hero, soft-shadow
  card grids, pill badges everywhere.
- **Cultural register:** technical, terse, self-assured. The product is a terminal tool; the docs
  should not sell, they should let a reader scan for the flag or the key they came for.

## 3. Visual Foundations

### 3a. Color

Sampled from `src/pkport/assets/logo.png`; these hex values are the brand.

- **Dark (primary):** `--bg #0A0E11`, `--bg-soft #0F151A`, `--panel #111A20`,
  `--border #1E2E36`, `--text #DCE9EE`, `--muted #8FA6B0`, `--accent #05EDF7`,
  `--accent-ink #04171A`, `--code-bg #0D1318`, `--danger #FFB454`
- **Light:** `--bg #F7FAFB`, `--bg-soft #EEF5F7`, `--panel #FFFFFF`, `--border #C5D8DE`,
  `--text #0B1B21`, `--muted #44606B`, `--accent #076A73`, `--accent-ink #FFFFFF`,
  `--code-bg #F0F7F9`, `--danger #8A4B00`
- **Usage rules:** accent is for links, focus rings, keyboard keys, version/tag strings, section
  numbers and section anchors — never for surface fills or large type. Danger amber only on the
  left rule of the protection callout. Hairlines (`--border`) do the separating that boxes used to
  do; panels are reserved for code blocks, kbd chips and the copy button.

### 3b. Typography

- **Display face:** `--sans` (`system-ui, -apple-system, "Segoe UI", Roboto, Helvetica, Arial`) —
  700 for h1/h2, 650 for cell headings, −0.018em to −0.03em tracking on the large sizes.
- **Body face:** same stack at 400, 16px / 1.6.
- **Structural face:** `--mono` (`ui-monospace, SFMono-Regular, Menlo, Consolas`) carries every
  label: `dt` labels, `th` headers, section numbers, step numbers, rail numbers, tags, dates,
  commit rows, prompt glyphs. Mono is the tool's voice; sans is the prose.
- **Type scale:** 11 / 11.5 / 12 / 13 / 13.5 / 14 / 14.5 / 15 / 16 / 17 / 20 / 24–32 (h2) /
  41–70 (h1). No webfont is loaded: no CDN is permitted, so identity comes from treatment and
  frequency, not from a downloaded face.
- **Weight discipline:** 700 h1/h2/brand, 650 cell headings, 600 h3, summary and link labels, 500
  mono labels and section numbers, 400 body.

### 3c. Spacing & rhythm

- **Base unit:** 2px; used values 4 / 6 / 8 / 10 / 12 / 14 / 16 / 18 / 22 / 26 / 28 / 44 / 84.
- **Shell:** gutter `clamp(18px, 4vw, 64px)`, shell max 1760px, rail 208px at ≥1180px, rail/content
  gap `clamp(24px, 3vw, 56px)`; one column below 1180px.
- **Section rhythm:** `padding: clamp(28px, 3vw, 42px) 0`, separated by a single hairline; first
  section has none.
- **Measure:** prose caps at `--measure: 70ch`; ledes at `62ch`; release-note bullets at `88ch`;
  wide structures (tables, code, grids, captures) cap at 1120px or their own natural width.

### 3d. Component seeds

- **Button:** two variants only, both ghost — `#theme-toggle` (bordered, 36px min height) and
  `.copy` (12px, sits inside the code block). No filled primary button exists on the page; links
  carry the actions.
- **Card / container:** **no cards.** `.card` is a hairline-topped spec cell (no fill, no radius,
  no shadow); the same rule shapes features, steps, the safety list, the explore index and commit
  rows. Code blocks and kbd chips are the only filled surfaces.
- **Facts strip:** a `dl` laid out as a hairline-ruled strip of mono label + value, used for
  build-generated facts (release, downloads). Not pills, not stat cards.
- **Disclosure:** native `<details>` is the one expand/collapse primitive — FAQ answers, the
  narrow-screen Contents drawer, and each changelog release. The summary is a hairline row with
  a mono `+`/`−` marker; a changelog summary carries the release name, a mono note count and the
  date, with the notes and the per-release GitHub link inside, and a release with no notes is a
  plain row instead of an empty panel.
- **Iconography:** none. The logo and the terminal captures are the only images. No emoji, no icon
  set, no illustrations.

## 4. Accessibility

- **Text contrast:** body ≥ 4.5:1, large text ≥ 3:1 — verified for both themes: dark text 15.6,
  muted 7.6, accent 13.3; light text 16.8, muted 6.4, accent 6.0–6.3.
- **Motion:** the only animation is smooth scrolling, disabled under
  `prefers-reduced-motion: reduce`; the global guard also kills transitions.
- **Focus indicators:** 2px solid `--accent` outline with 2px offset, 4px radius, on every
  focusable element; a `.skip-link` jumps to `#main`.
- **Alt text policy:** the logo in the header is decorative (`alt=""`); every screenshot and the
  hero logo carry a full sentence describing the terminal content or the mark.
- **Structure:** one `h1`, one `h2` per section, `nav` labels, `aria-current="true"` on the rail
  entry for the section in view, `scroll-padding-top` so anchors clear the sticky header.

## 5. Voice & Tone

- **Register:** technical, plain, confident; second person.
- **Sentence rhythm:** short sentences, concrete nouns (port, PID, exit code, socket table), no
  throat-clearing.
- **Words this brand uses:** picker, listener, socket, exit code, "asks first", "refused".
- **Words this brand refuses:** seamless, unlock, elevate, journey, supercharge, "blazing fast",
  delight.
- **Address:** "you", as in "whatever is on port 8080".

## 6. Implementation Practices

- **Token format:** CSS custom properties on `:root`, overridden by
  `@media (prefers-color-scheme: light)` and `:root[data-theme="light"|"dark"]`; one `<style>`
  block inside the generated page.
- **Component library convention:** bespoke, no framework, no build step; the page is one HTML
  document with ~40 lines of progressive-enhancement JS (theme toggle, copy buttons, rail
  scroll-spy) and reads complete with JS disabled.
- **Image treatment rules:** only the shipped logo and real terminal captures; captures are
  dark plates with a hairline border and are never upscaled beyond their natural width.
- **Grid system:** full-bleed shell = sticky contents rail + content column; inside the column,
  `repeat(auto-fit, minmax(...))` grids for cells, two-up pairs and link indexes.
- **Motion rules:** no transitions beyond colour/opacity defaults; smooth scroll only, guarded by
  `prefers-reduced-motion`.

## 7. Anti-Patterns

- **No gradient hero, glow or neon halo.** The palette is brand-mandated black + cyan; a glow makes
  it read like a generic dev-tool landing page.
- **No boxed card grids.** Twelve identical bordered cards is the template answer; hairlines and
  mono labels carry structure instead.
- **No nav bar with a dozen links.** Sections live in one contents rail (desktop) or one
  `<details>` drawer (narrow), numbered to match the section numbers on the page.
- **No centred narrow column.** The shell is full-bleed with a rail; prose is capped at a reading
  measure, tables/code/captures use the column.
- **No filled pill row for facts.** Build-generated facts are a hairline spec strip with mono
  labels; pills read as badges.
- **No wording that could describe any other tool.** Copy names ports, PIDs, exit codes and flags.

## 8. Decision-Making

1. **Accessibility floor is not negotiable.** If a colour or size choice fails AA, the choice
   changes, not the requirement.
2. **Facts have one owner.** Version, sizes, links, changelog and commits come from the builder;
   nothing factual is typed into the template.
3. **Structure before decoration.** If a divider, label or number does not encode something true
   (order, count, state), it is removed.
4. **Clarity over cleverness.** If a terminal-flavoured device makes a control harder to use, drop
   the device.
5. **Use the width, keep the measure.** Wide content fills the column; prose never exceeds 68ch.
6. **Restraint in colour.** Accent marks meaning (link, current section, key, number), not surfaces.

## 9. Workflow

1. Read this file before touching any pkport visual surface.
2. Facts change in their owner (release / `pyproject.toml` / builder), never in `docs/index.html`
   copy.
3. Write the structural change as a layout idea first: which column, which grid, which measure.
4. Apply tokens from §3a/§3b only — no new hex values, no new font stack.
5. Anti-pattern pass against §7; any hit is fixed or traced.
6. Accessibility pass: contrast in both themes, focus visible, reduced-motion guard, alt text.
7. Build with `uv run python scripts/build-site.py`, run `uv run pytest tests/`, and check the
   page at 1440, 1024 and 390 px in both colour schemes.
