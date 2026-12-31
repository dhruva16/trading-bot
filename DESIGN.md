# Design

A calm instrument for one person's money: dense, quiet, numbers first. All styles live in the `<style>` block of `static/index.html`. Dark is the default, light is one click away.

## Tokens

| Role | Dark | Light |
|---|---|---|
| Page / side rail / panel | `#14171b` / `#0f1215` / `#1b1f24` | `#fff` / `#f2f4f5` / `#f6f7f8` |
| Raised, selected / hover | `#242a30` / `#20252b` | `#e8ebee` / `#f1f3f5` |
| Lines | `#282e35`, stronger `#3a424b` | `#e2e6e9`, stronger `#c2c9d0` |
| Text / secondary / muted | `#e9ecef` / `#bcc3ca` / `#929ba5` | `#15191d` / `#414a53` / `#5e6872` |
| Up (good) / down (bad) / okay | `#3dba80` / `#f2666e` / `#dbab3d` | `#0b7a4b` / `#c42f3a` / `#885e00` |
| Focus ring, text selection | `#7ba6ff` | `#2a61d8` |
| Main button | text colour as the fill | same |
| Radius | 10px panels, 6px controls | same |

All text is at least 4.5:1 on every surface it sits on.

## Type

The system UI font (SF Pro on Mac) with tabular numerals everywhere. Body 14px, tables 13px, notes no smaller than 12px. Page title 22px, section title 17px, the one big figure per page 34px. Sentence case, no uppercase labels.

## Layout

- **Side rail:** pages, then every holding with today's move, then recent stocks. On phones it becomes a bottom bar.
- **Page top:** one big figure with its chart on the left, a 300px column of short lists on the right, then one strip of key facts between two lines.
- **Sections** are separated by space and hairlines. Filled panels are only for AI verdicts and forms, and never sit inside each other.
- **Stock pages** put the detail in tabs, so nothing is a long scroll.

## Rules

- **Colour carries meaning only:** green and red are up/down or good/bad, amber is okay or careful. Everything else is neutral, buttons included. No gradients (except the faint fill under a chart line), glows or emoji.
- **Price on a scale** (`scale()`): the page's own mark. The dot is the price now, the bar is the fair or yearly range, the amber tick is the alert price. Use it wherever a price is compared with a range.
- **Charts:** one line that matters in full strength, comparisons dashed and muted, the reading under the chart follows the pointer. Changing the period keeps the chart in place.
- **Live updates** go through `morph()`, which changes only what differs. Never rebuild a page's HTML on a timer.
- **Notes on labels:** `tip()` for every explanation, dotted underline on the label only. No paragraph saying what a section is.
- **Loading** shows page-shaped blocks, not a lone spinner. Errors say what failed and offer "Try again".
- **Numbers:** right-aligned columns (`NUMCOL`), a real minus sign, a sign and a colour on every change.
- **Icons:** small drawn SVGs from the `IC` set.
- **Movement:** state changes only, 150 to 200ms, off when the Mac asks for reduced motion.
