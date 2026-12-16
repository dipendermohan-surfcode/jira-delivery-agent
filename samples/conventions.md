# Repo conventions

Copy to `.agent/conventions.md` in the site repo. The agent loads this into every
planning prompt. Grow it from review feedback: each time a human corrects the agent
for something not written down, write it down here.

## Stack

- Plain HTML, CSS and JavaScript. No framework, no bundler, no package manager.
- One stylesheet, `styles.css`, shared across pages. Do not add per-page stylesheets.
- Vanilla JS only, in `scripts.js`. No jQuery, no CDN libraries.

## Files and naming

- Pages live at the repo root as `<name>.html`, lowercase, hyphenated.
- Images go in `images/`, lowercase and hyphenated, with the format in the extension.
- Never edit anything under `.github/`.

## Markup

- One `<h1>` per page, heading levels in order, no skipping.
- Landmarks on every page: `<header>`, `<nav>`, `<main>`, `<footer>`.
- Every form control has a visible `<label>` bound by `for`/`id`.
- Every `<img>` has `alt`. Decorative images use `alt=""`.
- Buttons that submit are `<button type="submit">`, never a styled `<div>`.

## CSS

**All styling goes in `styles.css`. Never use a `style` attribute in HTML.**
Inline styles cannot be reused, cannot be overridden, and are invisible to anyone
reading the stylesheet. If an element needs styling, give it a class and write the
rule in `styles.css`.

- Reuse an existing class before inventing a new one. Read `styles.css` first and
  check whether `.card`, `.lede`, `.callout` or similar already does the job.
- A new class gets its rule added to `styles.css`, grouped with related rules, not
  appended at the bottom.
- Mobile first. Base styles are the small-screen case; `min-width` media queries add to them.
- Breakpoints: 375, 768, 1440.
- Use the existing custom properties in `:root`. Do not introduce new colour literals.
- No `!important`.

## Links and paths

**Always use relative paths: `styles.css`, not `/styles.css`.**
This site is served from a subpath on GitHub Pages, so an absolute path resolves to
the domain root and 404s in production while working perfectly on localhost.

## Line endings

- LF everywhere, enforced by `.gitattributes`. Never reformat a file you did not change.
