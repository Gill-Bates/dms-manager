# IP geolocation

IP addresses in the web interface show their country, country flag and autonomous system number (ASN), with the
network operator when available. This includes log peers, diagnostic results and the source IP of audit events.
The original address remains visible. Raw log lines retain their original text for selection and copying.

| State | Display |
| --- | --- |
| Public address with GeoIP data | Country flag, country and ASN; individual fields can be unknown. |
| Private, loopback or another non-public address | No geographic or ASN assignment. |
| Databases loading or unavailable, or address absent from them | An unavailable or unknown status rather than an invented location. |

Geolocation is an approximate database assignment. It identifies neither a person nor the physical location of a
mail client, and a VPN or proxy can make it describe the intermediary network.

## Database downloads and privacy

When a view requests geolocation for a public IP, the manager starts downloading the GeoLite2 City and ASN databases
from the P3TERX mirror on GitHub in the background and refreshes them automatically. Outbound HTTPS access to
GitHub and its download hosts is needed to obtain updates. The manager continues to run when a download fails.
The database cache lives in the temporary directory; the Compose stack downloads a new copy after its temporary
filesystem is created again.

Address lookups use the local database files: the manager does not send displayed IP addresses to a geolocation
service. Flags are bundled with the application and served from the manager, without an external image request.
