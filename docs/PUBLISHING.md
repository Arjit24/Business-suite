# Publishing a release

How the installers and the website reach people. The code can stay private:
only the installers and the website are public.

```
tag v0.3.0 ──► Desktop workflow ──► draft GitHub release (installers attached)
                                          │  you check it and click Publish
                                          ▼
                                   Publish workflow ──► Cloudflare R2: downloads.<your domain>/v0.3.0/…
                                                    └─► Cloudflare Pages: the website, linking there
```

## One-time setup on Cloudflare

You need a Cloudflare account with your domain on it (its DNS managed by
Cloudflare). Below, `example.com` stands for your domain; pick the names you like.

1. **Storage for the installers.** In the Cloudflare dashboard: *R2 Object
   Storage → Create bucket*, named e.g. `business-suite-downloads`.
   Then the bucket's *Settings → Custom Domains → Connect Domain*:
   `downloads.example.com`. Files are then public at
   `https://downloads.example.com/v0.2.0/Business-Suite-Setup-0.2.0-windows.exe`.
   (R2 has no charge for downloads, and the first 10 GB stored are free.)
2. **A key to upload with.** *R2 → Manage API tokens → Create API token*:
   permission *Object Read & Write*, limited to that bucket. Keep the
   *Access Key ID* and *Secret Access Key* it shows.
3. **The website.** *Workers & Pages → Create → Pages → Upload assets*,
   project name e.g. `business-suite` (upload any file once to create it).
   Then the project's *Custom domains → Set up a custom domain*: e.g.
   `suite.example.com`.
4. **A token to deploy the website.** *My Profile → API Tokens → Create
   Token → Custom token*, permission *Account → Cloudflare Pages → Edit*.
5. **Your account ID**: on the right of the dashboard's *Workers & Pages*
   overview (or in the address bar after `dash.cloudflare.com/`).

## One-time setup on GitHub

In the repository: *Settings → Secrets and variables → Actions*.

| Kind | Name | Value |
|---|---|---|
| Secret | `R2_ACCESS_KEY_ID` | from step 2 |
| Secret | `R2_SECRET_ACCESS_KEY` | from step 2 |
| Secret | `CLOUDFLARE_API_TOKEN` | from step 4 |
| Variable | `CLOUDFLARE_ACCOUNT_ID` | from step 5 |
| Variable | `R2_BUCKET` | e.g. `business-suite-downloads` |
| Variable | `DOWNLOAD_URL` | e.g. `https://downloads.example.com` |
| Variable | `PAGES_PROJECT` | e.g. `business-suite` |
| Variable | `SOURCE_URL` | leave unset while the repository is private |

Until `CLOUDFLARE_ACCOUNT_ID` exists, the Publish workflow skips itself.

## Each release

1. Set the version in `suite/__init__.py` and `pyproject.toml`, merge to `main`.
2. Tag it: `git tag v0.3.0 && git push origin v0.3.0`. The Desktop workflow
   builds and tests the Windows and Mac apps and makes a **draft** release.
3. Check the draft on GitHub (try an installer), then click **Publish release**.
   The Publish workflow uploads the installers to R2, checks every download
   link answers, and deploys the website.

To publish (or re-publish) an existing release by hand: *Actions → Publish →
Run workflow*, tag `v0.2.0`.

## Before sharing with testers

- Download each installer from the website on a clean machine and open it:
  expect the "unknown developer" steps on the Help page until the apps are signed.
- Set up the business, add a second user, sign in as them with the temporary
  password, and try "Forgot your password?" both ways (email link if email is
  set up; the Owner's recovery key otherwise).
- Make a backup, then restore it.

## Not covered yet

- **Code signing** (no warnings on first open) needs an Apple Developer
  account and a Windows signing certificate.
- **A ready-made Docker image** for server installs: today the server guide
  builds from the source code, so testers need access to the repository.
