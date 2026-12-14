# Reverse proxy

Run DMS Manager behind a reverse proxy under its own address without a sub-path, for example
`https://dms.example.org/`. TLS ends at the proxy, which forwards all paths, including `/api/v1/`, `/ui/`,
`/static/` and `/csp-report`, to port 8000 of the manager.

## Caddy

The Compose file publishes the manager on `127.0.0.1:8000` of the Docker host. Caddy on the same host needs only this:

```caddyfile
dms.example.org {
    reverse_proxy 127.0.0.1:8000
}
```

Replace `dms.example.org` with your DNS name. For an HTTP upstream Caddy keeps the original `Host` header and sets
`X-Forwarded-For` and `X-Forwarded-Proto`. The host must match the public address, or the CSRF origin check fails.
See [Caddy: reverse_proxy](https://caddyserver.com/docs/caddyfile/directives/reverse_proxy#headers).

The repository ships a `Caddyfile` with more settings: HSTS, a 1 MiB request body limit that matches the application
default, JSON access log, and no compression for the live update stream `/ui/events`. Set `DMS_MANAGER_DOMAIN` and
`DMS_MANAGER_UPSTREAM` to use it.

If Caddy runs in a container, `127.0.0.1` points to the Caddy container. Use a shared frontend network and the
upstream `manager:8000`. The DMS container opens no HTTP ports.

## Trusted proxies

Set `DMS_MANAGER_TRUSTED_PROXIES` to the IP address of the proxy **as the manager sees its connection**. With Docker
port forwarding this can be the address of the bridge gateway. The Compose stack passes the variable on.

```bash
# Example address: replace it with the real peer address of the proxy.
export DMS_MANAGER_TRUSTED_PROXIES=192.0.2.10
```

The comma-separated list takes IPv4 and IPv6 addresses and CIDR networks. Without an entry the manager ignores
forwarded headers. `*` and invalid entries prevent the start. Keep the list to your own proxy and make the backend
port reachable only for it.

Only for a trusted direct peer does the manager use `X-Forwarded-Proto` (HTTPS and the `Secure` cookie attribute) and
`X-Forwarded-For` (audit, login lockout and rate limiting). In a proxy chain, the first untrusted address from the
right counts. The proxy must set these headers itself and must not pass on foreign values. `X-Forwarded-Host`,
`X-Real-IP` and `Forwarded` are not evaluated.

### Warning about an unlisted proxy

If a request from a private IPv4 peer (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`) carries `X-Forwarded-For` or
`Forwarded` and the peer is not trusted, the manager logs one warning per process:

```text
request from private peer 172.18.0.1 carries X-Forwarded-For or Forwarded, but the peer is not trusted; all clients behind it share one rate limit. Add the proxy to DMS_MANAGER_TRUSTED_PROXIES
```

All users then share one [rate limit](../security/rate-limiting.md). The manager still ignores the header. List the
proxy in `DMS_MANAGER_TRUSTED_PROXIES` and restart the manager.

## Origin check behind TLS

State-changing session requests need a valid `Origin` header and CSRF token, also behind a proxy. The manager compares
the full origin (scheme, host and port) with the scheme of the connection and the `Host` header. When TLS ends at
the proxy, the request reaches the manager over HTTP. Without a matching `DMS_MANAGER_TRUSTED_PROXIES` entry the
scheme stays `http` while the browser sends `Origin: https://dms.example.org`. Then every state-changing session
request, including the sign-in, fails with HTTP 403 `csrf_failed`.

If the proxy passes `Host` unchanged, the `DMS_MANAGER_TRUSTED_PROXIES` entry is enough. If the proxy cannot be listed
or rewrites `Host`, release the public address explicitly with `DMS_MANAGER_ALLOWED_ORIGINS`: a comma-separated list
of full origins without a path. The Compose stack passes this variable on.

```bash
export DMS_MANAGER_ALLOWED_ORIGINS=https://dms.example.org
```

!!! note "Own Uvicorn command"
    `python -m app` already disables Uvicorn's own proxy header handling. With your own Uvicorn command, pass
    `--no-proxy-headers`, so that only the configured middleware decides about forwarded headers.

## Check the setup

Through the public HTTPS address, check that:

- `/health` answers.
- local assets load.
- the sign-in sets cookies with `Secure`, `HttpOnly` and `SameSite=Strict`.
- a state-changing session request without `Origin` or CSRF token returns HTTP 403.
- `/ui/events`, the live update stream, is passed through without response buffering.
