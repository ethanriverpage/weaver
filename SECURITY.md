# Security Policy

Weaver holds personal data about other people and the credentials of your accounts, so please report problems privately.

## Reporting a Vulnerability

Use **Security → Report a vulnerability** on the [GitHub repository](https://github.com/ethanriverpage/weaver/security/advisories/new). Don't open a public issue, and don't include real contact data or credentials.

Say what's affected, how to reproduce it, and what somebody could do with it. This is a personal project, so there's no guaranteed response time.

## Supported Versions

Fixes land on `main`. Only the latest version is supported.

## Running Weaver Safely

- Put it behind HTTPS and keep port 8000 private to your reverse proxy
- Use a long `WEAVER_ADMIN_PASSWORD`, or [single sign-on](docs/Single-Sign-On.md)
- Keep `WEAVER_SECRET_KEY` private and backed up, apart from the database backups
- Treat backups as sensitive: they contain every contact and note, unencrypted
- Give each device and agent its own credential, with only the scopes it needs

See [Access and Security](docs/Access-and-Security.md) for how sign-in works.
