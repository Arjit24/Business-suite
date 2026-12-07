# Vendored front-end files

Everything the browser loads is in this repository, so the suite works offline
and never calls a CDN (`tests/test_offline_assets.py` enforces this).

| Library | Version | File | Licence | Source | SHA-256 of the file |
|---|---|---|---|---|---|
| htmx | 2.0.4 | `htmx/htmx.min.js` | 0BSD (`htmx/LICENSE`) | npm `htmx.org@2.0.4`, `dist/htmx.min.js` | `e209dda5c8235479f3166defc7750e1dbcd5a5c1808b7792fc2e6733768fb447` |
| Lucide icons | 1.82.0 | `lucide/sprite.svg` (75 icons, built by `make_icon_sprite.py`) | ISC (`lucide/LICENSE`) | npm `lucide-static@1.82.0`, `icons/*.svg` | `bf1022cfbe4d43d93bbca3ecc7f57d08c91eabe686302d3072a2b8ca0d78dc5e` |
| Young Serif (headings and figures, one weight) | 5.3.1 | `fonts/young-serif-latin-400-normal.woff2` | SIL OFL 1.1 (`fonts/LICENSE-YoungSerif.txt`) | npm `@fontsource/young-serif@5.3.1`, `files/` | `6ba68b9927ad2a640d32cbea050ffc2b5d0ae6cbaa785afe470da9d6bf0ef39f` |
| | | `fonts/young-serif-latin-ext-400-normal.woff2` | | | `9e6eb8e5e38f9dcbab1ea58e2f30a4d6dfdb5b3bb602bfbff9305bca1d4060f6` |
| Spline Sans (variable 300–700, text) | 5.3.1 | `fonts/spline-sans-latin-wght-normal.woff2` | SIL OFL 1.1 (`fonts/LICENSE-SplineSans.txt`) | npm `@fontsource-variable/spline-sans@5.3.1`, `files/` | `64513365c2d82a4ba56470e830577247342ffbf54ed8dc8df011957db5d65a9e` |
| | | `fonts/spline-sans-latin-ext-wght-normal.woff2` | | | `2c2e7ddfe8d6b0b445d29f0f73a8fe8fe2893d5c561fbe98644eda47a9a20f7f` |

The suite's own stylesheet (`static/suite/suite.css`) styles everything; there
is no CSS framework. The fonts are the website's (`website/fonts/` has the same files) and cover Latin scripts, including ₹ and €.

## Updating

1. `npm pack htmx.org@<version> @fontsource/young-serif@<version> @fontsource-variable/spline-sans@<version> lucide-static@<version>` in an empty temporary
   folder (npm checks each package against its published integrity hash, and
   `pack` runs no install scripts).
2. Unpack and copy the same files over the ones here, with their licence files.
   For the icons, run `.venv/bin/python static/vendor/make_icon_sprite.py <unpacked>/package`
   (add a name to its `ICONS` list to make a new icon available).
3. Update the table above (`shasum -a 256 <file>`), then run `pytest`.
