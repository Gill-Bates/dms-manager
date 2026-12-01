# Rate limiting

The manager limits requests per client address and endpoint group. A client over the limit gets HTTP 429 with the
code `rate_limited` and the header `Retry-After` in seconds.

## Groups and defaults

| Group | Applies to | Default |
| --- | --- | --- |
| `login` | `/login`, `/api/v1/auth/login`, and `POST` on `/ui/login` | 10 requests per 60 s |
| `api` | all other paths below `/api/` | 300 requests per 60 s |
| `ui` | all other paths, including `/ui/` | 600 requests per 60 s |
| `static` | `/static/` | 1200 requests per 60 s |
| `health` | `/health` | 120 requests per 60 s |
| `csp-report` | `/csp-report` | 30 requests per 60 s |

Showing the sign-in form is a page view of the `ui` group; only submitting it counts for `login`.

## Change a limit

Set `DMS_MANAGER_RATE_LIMIT_<GROUP>` to `<requests>/<seconds>`. Write the group in upper case and replace `-` with
`_`, for example for the group `csp-report`:

```bash
DMS_MANAGER_RATE_LIMIT_CSP_REPORT=60/60
```

An invalid value, such as a missing window or zero requests, stops the start with a message that names the variable.
The Compose file does not pass these variables on; add them to the `environment` section of the `manager` service.

## Client address

The limit counts the address of the connecting peer. Behind a reverse proxy every request has the proxy's address
until you list the proxy in `DMS_MANAGER_TRUSTED_PROXIES`. See [Reverse proxy](../configuration/reverse-proxy.md#trusted-proxies).

The counters live in the memory of the process, so a restart resets them.
