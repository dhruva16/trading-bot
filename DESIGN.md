# Design

Dark trading app, done properly: calm, dense, numbers first. The benchmark is TradingView and Koyfin. All styles live in the `<style>` block of `static/index.html`.

## Tokens

| Role | Value |
|---|---|
| Page / panel / raised | `#0c0d0f` / `#131417` / `#1a1c20` |
| Hover | `#1f2125` |
| Lines | `#24262b`, stronger `#31343a` |
| Text / secondary / muted | `#e4e5e7` / `#b6b9bf` / `#8a8e96` (≥ 5:1 on panels) |
| Up (good) / down (bad) / okay | `#26a96c` / `#e5484d` / `#d4a72c` |
| Accent: links, focus, selection | `#4b84f0` (links `#6b9bf5`) |
| Primary button | `#2e66d6`, white text (5.3:1) |
| Radius | 8px panels, 6px controls |

## Type

- **Font:** the system UI font (SF Pro on Mac), with tabular numerals everywhere.
- **Body:** 14px.
- **Section titles:** 14px semibold, sentence case. No uppercase labels.
- **Stock name:** 22px.
- **Price:** 30px.

## Rules

- **Colour:**
  - Green and red only mean up/down or good/bad.
  - The accent marks only what you can act on, plus focus.
  - No gradients, glows or emoji.
- **Icons:** small drawn SVGs, all from the `IC` set in the script.
- **Number columns:** right-aligned. The table header names that count as numbers are listed in `NUMCOL`.
- **Folding sections:** AI sections are folded down to their verdict or one-liner. They open with a chevron, never a ▾ or ▸ glyph.
- **Explanations:**
  - No paragraph saying what a section is or how many agents it uses.
  - Explanations go in hover tips on the labels.
  - The disclaimer appears once, in the footer.
- **Stock page order:** price, chart, key figures, then the AI sections, then full details.
