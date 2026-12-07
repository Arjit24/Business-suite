# Website fonts

The download site's fonts. The app uses the same two, from its own copy in
`static/vendor/fonts/` (keep both in step when updating). `website/build.py` copies this folder into the build,
so the site loads nothing from other servers.

| Font | Version | Files | Licence | Source | SHA-256 |
|---|---|---|---|---|---|
| Young Serif (headings, one weight) | 5.3.1 | `young-serif-latin-400-normal.woff2` | SIL OFL 1.1 (`LICENSE-YoungSerif.txt`) | npm `@fontsource/young-serif@5.3.1`, `files/` | `6ba68b9927ad2a640d32cbea050ffc2b5d0ae6cbaa785afe470da9d6bf0ef39f` |
| | | `young-serif-latin-ext-400-normal.woff2` | | | `9e6eb8e5e38f9dcbab1ea58e2f30a4d6dfdb5b3bb602bfbff9305bca1d4060f6` |
| Spline Sans (text, variable 300–700) | 5.3.1 | `spline-sans-latin-wght-normal.woff2` | SIL OFL 1.1 (`LICENSE-SplineSans.txt`) | npm `@fontsource-variable/spline-sans@5.3.1`, `files/` | `64513365c2d82a4ba56470e830577247342ffbf54ed8dc8df011957db5d65a9e` |
| | | `spline-sans-latin-ext-wght-normal.woff2` | | | `2c2e7ddfe8d6b0b445d29f0f73a8fe8fe2893d5c561fbe98644eda47a9a20f7f` |

The `-ext` files hold extended Latin and currency signs such as ₹; browsers
fetch them only when a page uses one of those characters (`unicode-range` in
`site.css`).

To update: `npm pack @fontsource/young-serif@<version> @fontsource-variable/spline-sans@<version>`
in an empty temporary folder, unpack, copy the files above from `package/files/`
and `package/LICENSE`, and update this table.

The pairs considered before choosing are in `docs/design/font-pairs.html`.
