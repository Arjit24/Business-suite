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

Below, `example.com` stands for your domain, and `downloads.example.com` and
`orvel.example.com` for the two subdomains; pick the names you like. Each
subdomain is created by connecting it in the Cloudflare dashboard, which adds
its DNS record and HTTPS certificate for you: you don't add DNS records by hand.

### A. Put the domain on Cloudflare (skip if it already shows *Active*)

R2's custom domains need the domain's DNS to be managed by Cloudflare.

1. At dash.cloudflare.com: *Add a domain* → `example.com` → the *Free* plan.
2. Cloudflare copies the domain's existing DNS records. Check them against
   your current DNS provider (above all your website and email `MX` records),
   so nothing stops working.
3. Cloudflare shows two nameservers (like `anna.ns.cloudflare.com`). At the
   registrar where you bought the domain, replace its nameservers with these two.
4. Wait until the domain shows *Active* (minutes to a few hours; Cloudflare
   emails you).

### B. The downloads subdomain (installers, in R2)

1. *R2 Object Storage → Create bucket*: name `orvel-downloads`, default
   location. (R2 may ask for a payment method; there's no charge for
   downloads, and the first 10 GB stored are free.)
2. Open the bucket: *Settings → Custom Domains → Add*: `downloads.example.com`.
   Cloudflare creates the subdomain. Wait until it shows *Active*.
3. Leave the *Public Development URL* (`r2.dev`) switched off.

Files are then public at
`https://downloads.example.com/v0.3.0/Orvel-Setup-0.3.0-windows.exe`.

### C. A key to upload with

*R2 Object Storage → Manage API tokens → Create API token* (an account
token): permission *Object Read & Write*, limited to the `orvel-downloads`
bucket. Keep the *Access Key ID* and *Secret Access Key*: they're shown once.

### D. The website subdomain (Pages)

1. *Workers & Pages → Create → Pages → Upload assets*: project name `orvel`;
   upload any one file (e.g. a blank `index.html`) to create the project. The
   Publish workflow replaces it.
2. The project's *Custom domains → Set up a custom domain*:
   `orvel.example.com` → *Activate domain*. Cloudflare creates the subdomain
   and its certificate. Wait until it shows *Active*.

If the domain's DNS stays elsewhere, the website still works: add the
`CNAME` record Cloudflare shows (name `orvel`, target `orvel.pages.dev`) at
your DNS provider. The downloads subdomain does need the domain on Cloudflare.

### E. A token to deploy the website

*My Profile → API Tokens → Create Token → Create Custom Token*: name
`orvel-pages-deploy`, permission *Account → Cloudflare Pages → Edit*,
account resources: only your account. Keep the token: it's shown once.

### F. Your account ID

On the right of the *Workers & Pages* overview, or in the address bar after
`dash.cloudflare.com/`.

### Check

- `https://downloads.example.com/` answers with a Cloudflare error page
  (not "this site can't be reached"): the subdomain exists.
- `https://orvel.example.com/` shows the file uploaded in D1.

## One-time setup on GitHub

In the repository: *Settings → Secrets and variables → Actions*.

| Kind | Name | Value |
|---|---|---|
| Secret | `R2_ACCESS_KEY_ID` | from C |
| Secret | `R2_SECRET_ACCESS_KEY` | from C |
| Secret | `CLOUDFLARE_API_TOKEN` | from E |
| Variable | `CLOUDFLARE_ACCOUNT_ID` | from F |
| Variable | `R2_BUCKET` | e.g. `orvel-downloads` |
| Variable | `DOWNLOAD_URL` | e.g. `https://downloads.example.com` |
| Variable | `PAGES_PROJECT` | e.g. `orvel` |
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
