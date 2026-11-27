# Vendored front-end files

Everything the browser loads is in this repository, so the suite works offline
and never calls a CDN (`tests/test_offline_assets.py` enforces this).

| Library | Version | File | Licence | Source | SHA-256 of the file |
|---|---|---|---|---|---|
| htmx | 2.0.4 | `htmx/htmx.min.js` | 0BSD (`htmx/LICENSE`) | npm `htmx.org@2.0.4`, `dist/htmx.min.js` | `e209dda5c8235479f3166defc7750e1dbcd5a5c1808b7792fc2e6733768fb447` |
| Lucide icons | 1.82.0 | `lucide/sprite.svg` (75 icons, built by `make_icon_sprite.py`) | ISC (`lucide/LICENSE`) | npm `lucide-static@1.82.0`, `icons/*.svg` | `bf1022cfbe4d43d93bbca3ecc7f57d08c91eabe686302d3072a2b8ca0d78dc5e` |
| Sora (variable) | 5.3.0 | `fonts/sora-latin-wght-normal.woff2` | SIL OFL 1.1 (`fonts/LICENSE-Sora.txt`) | npm `@fontsource-variable/sora@5.3.0`, `files/` | `fa26406eeda9a3c6ec3d9ea8813c3045d6dc755e30c716d5c094e8ef43be5a7f` |
| | | `fonts/sora-latin-ext-wght-normal.woff2` | | | `c163c536f68befd99a83d4f17e8b88030e7f54229688a45c44f70c7149db7385` |
| IBM Plex Sans (variable) | 5.3.0 | `fonts/ibm-plex-sans-latin-wght-normal.woff2` | SIL OFL 1.1 (`fonts/LICENSE-IBMPlexSans.txt`) | npm `@fontsource-variable/ibm-plex-sans@5.3.0`, `files/` | `e2291e842cf5af167122a22881a740c7f2dda7716f1e8cd76680264f4a859470` |
| | | `fonts/ibm-plex-sans-latin-ext-wght-normal.woff2` | | | `d160e20920ae4d6556518d352d3af27a74e9b0de3d8fe17b1c1044fc75aa2f81` |

The suite's own stylesheet (`static/suite/suite.css`) styles everything; there
is no CSS framework. The fonts cover Latin scripts, including ₹ and €.

## Updating

1. `npm pack htmx.org@<version> @fontsource-variable/sora@<version> @fontsource-variable/ibm-plex-sans@<version> lucide-static@<version>` in an empty temporary
   folder (npm checks each package against its published integrity hash, and
   `pack` runs no install scripts).
2. Unpack and copy the same files over the ones here, with their licence files.
   For the icons, run `.venv/bin/python static/vendor/make_icon_sprite.py <unpacked>/package`
   (add a name to its `ICONS` list to make a new icon available).
3. Update the table above (`shasum -a 256 <file>`), then run `pytest`.
