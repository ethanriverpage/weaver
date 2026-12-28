# Access and Security

Every endpoint except `GET /health` (liveness only) and the console's static files requires credentials:

| Who | Credential | How |
|---|---|---|
| You, in the console | `WEAVER_ADMIN_USERNAME` / `WEAVER_ADMIN_PASSWORD`, or single sign-on | Sign in at `/console`. This gives an HttpOnly session cookie, and writes must send the `X-CSRF-Token` the session returns. With an OIDC provider configured ([Single Sign-On](Single-Sign-On.md)) there's a **Sign in with …** button; the password stays as break-glass unless `WEAVER_PASSWORD_LOGIN=off`. |
| Agents and scripts | API token (`wvr_pat_…`), scopes `read` / `write` / `admin` | `POST /admin/api-tokens` (shown once) → `Authorization: Bearer …` |
| Phones and other CardDAV clients | One app password per device | `POST /admin/app-passwords` (shown once) → your Weaver username + that password |

The operator password never works as Basic auth on the API. Integration secrets sent to `/admin/accounts` are write-only and encrypted with `WEAVER_SECRET_KEY`. Repeated failures lock the username for 15 minutes; console logins and CardDAV attempts are counted separately. Everything is logged to `/admin/auth-events`. Outside `local`/`test`, Weaver refuses to start without a strong `WEAVER_ADMIN_PASSWORD` and a `WEAVER_SECRET_KEY`, and the `/docs` UI is off.

## Reporting a vulnerability

See [SECURITY.md](https://github.com/ethanriverpage/weaver/blob/main/SECURITY.md).
