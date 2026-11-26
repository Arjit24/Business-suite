# Vendored front-end files

Everything the browser loads is in this repository, so the suite works offline
and never calls a CDN (`tests/test_offline_assets.py` enforces this).

| Library | Version | File | Licence | Source | SHA-256 of the file |
|---|---|---|---|---|---|
| htmx | 2.0.4 | `htmx/htmx.min.js` | 0BSD (`htmx/LICENSE`) | npm `htmx.org@2.0.4`, `dist/htmx.min.js` | `e209dda5c8235479f3166defc7750e1dbcd5a5c1808b7792fc2e6733768fb447` |
| Pico CSS | 2.0.6 | `pico/pico.min.css` | MIT (`pico/LICENSE.md`) | npm `@picocss/pico@2.0.6`, `css/pico.min.css` | `dd5fd5591afd81ee21dcc117ad85c014dc3f1f19dc2d7b7d101ea0acc29274c2` |

## Updating

1. `npm pack htmx.org@<version> @picocss/pico@<version>` in an empty temporary
   folder (npm checks each package against its published integrity hash, and
   `pack` runs no install scripts).
2. Unpack and copy the same files over the ones here, with their licence files.
3. Update the table above (`shasum -a 256 <file>`), then run `pytest`.
