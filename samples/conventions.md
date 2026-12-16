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

- Mobile first. Base styles are the small-screen case; `min-width` media queries add to them.
- Breakpoints: 375, 768, 1440.
- Use the existing custom properties in `:root`. Do not introduce new colour literals.
- No `!important`.

## Line endings

- LF everywhere, enforced by `.gitattributes`. Never reformat a file you did not change.
