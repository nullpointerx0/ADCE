# Optional NetBird and Caddy access

This is a local setup guide, not a public deployment or a completion of Part B. **The Caddy/NetBird setup below has not been deployed or verified in the isolated container test.** The demo has no authentication or CSRF protection, and some GET requests change data. A reverse proxy and an overlay network do not fix those limitations. Use only with trusted peers who are allowed to operate the demo, and follow the network access controls in [SECURITY_DEMO.md](SECURITY_DEMO.md).

Keep the Compose page bound to `127.0.0.1:8765`. On the same host, choose its actual NetBird address as `NETBIRD_IP` and an available proxy port such as `8080`. For a private HTTP-only example, put the following in a local Caddyfile, replacing the address with the host's actual address:

```caddyfile
http://NETBIRD_IP:8080 {
    bind NETBIRD_IP
    reverse_proxy 127.0.0.1:8765 {
        header_up Host 127.0.0.1:8765
    }
}
```

Set `ADCE_ALLOWED_ORIGINS=http://NETBIRD_IP:8080` in the deployment's private `.env`, substituting the actual address. Since the proxy rewrites Host to the existing loopback allowlist entry, `ADCE_ALLOWED_HOSTS` may remain empty. If the proxy instead forwards a different Host, add its exact `host:port` to `ADCE_ALLOWED_HOSTS`. Origins include scheme and port; entries are comma-separated, exact matches, and wildcards are refused. Restart the demo service with `docker compose up -d demo-ui` after editing `.env`, then check both allowed and refused requests. Do not put generated secret values into documentation or source control.

On a Linux host whose NetBird interface is actually `wt0`, an example UFW rule restricting the proxy port to the specified overlay range is:

```sh
sudo ufw allow in on wt0 from 100.64.0.0/10 to any port 8080 proto tcp
```

Verify the interface name, overlay range, existing firewall policy and actual listener with the host's network tools. Do not open the API or database ports. On Windows, run PowerShell as administrator and substitute the actual local NetBird IP; the local-address and remote-address scopes both matter:

```powershell
New-NetFirewallRule -DisplayName 'ADCE NetBird demo' -Direction Inbound -Action Allow -Protocol TCP -LocalPort 8080 -LocalAddress 'NETBIRD_IP' -RemoteAddress '100.64.0.0/10'
```

Remove or disable this rule when the temporary access is no longer needed. Keep the Caddyfile, private addresses and access credentials in local setup, not in the repository. The example is not a substitute for an access review or Part B hardening.
