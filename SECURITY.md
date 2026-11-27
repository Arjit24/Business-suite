# Security policy

Business Suite holds business data (customers, orders, money), so security reports are very welcome.

## Supported versions

The project is pre-release. Only the latest code on the `main` branch gets security fixes.

## Reporting a vulnerability

**Please don't report security problems in public issues, discussions or pull requests.**

Report them privately through GitHub: open the repository's **Security** tab and choose **Report a vulnerability** (GitHub private vulnerability reporting). Only the maintainers can see the report.

Please include:

- what the problem is and what an attacker could do with it,
- the steps to reproduce it (a proof of concept helps),
- the version or commit you tested, and your setup (desktop or server, SQLite or Postgres),
- whether you'd like to be credited, and how.

## What happens next

- We aim to acknowledge your report within **7 days** and keep you updated as we investigate.
- We'll agree a disclosure date with you once a fix is ready, and credit you in the release notes unless you'd rather we didn't.
- Please give us a reasonable time to fix the problem before telling others about it.

## Scope

In scope: this repository's code, including the default settings, sign-in and lockout, roles and permissions, the audit log, the setup wizard, and the module system.

Out of scope: problems that need an attacker to already control the computer or the data folder, missing hardening on deployments that ignore the documented settings (for example running with `SUITE_DEBUG=1` on the internet), and denial of service by sheer volume.
