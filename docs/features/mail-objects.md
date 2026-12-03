# Domains, mailboxes and aliases
The pages *Domains*, *Mailboxes* and *Aliases* list what DMS holds and stage changes. A change is written to DMS only
after the plan is confirmed, see [Changes and drift](changes-and-drift.md). The REST API reads these objects
(`/domains`, `/mailboxes`, `/aliases`, `/quotas`, `/dkim/{domain}`) and stages changes through change sets.
## Domains
- *Add* and *Remove* stage a domain as managed or not managed.
- *DNS check* and *TLS check* test the DNS records and the certificates of a domain. They need the permission
  `operational_action.execute`.
- The page shows the DKIM state of each domain.
- The DKIM, SPF and DNS check forms are prefilled and never query DNS while the page loads. The domain is the first
  managed domain (a list offers the others). The DKIM selector and expected record come from a staged key or the
  active selector; a published record is shown as *Published* and never becomes the expected value. The SPF builder
  starts from the cached published SPF record when it parses. The DNS check starts from the mail host of the setup and
  the cached published SPF and DMARC records. *Look up* fetches the published records; findings (missing, mismatch,
  `+all`, more than 10 SPF lookups, key differs from the staged key, lookup failed) appear as warnings. A DNS match
  does not mean that DMS signs mail or that the installation is production ready.
- The *DKIM* tab verifies the published DKIM record of a selector. For an Administrator (permission `settings.manage`)
  it also offers *DKIM key staging*: *Generate key* creates an RSA 2048 key for a domain and selector in the staging
  directory and shows the public DNS TXT record (`<selector>._domainkey.<domain>` and its value) to copy. The page shows
  "Key generated in staging only. This key is not installed and is not used for signing. Existing active selectors remain unchanged." A staged key does not sign mail, and the
  manager does not install keys. Only a domain from the mail server's domain list is accepted. Generation is refused
  when a productive key for the pair exists or cannot be ruled out. When the domain already has an active selector, the
  result names it next to the staged selector; signing does not switch. Create productive keys with `setup config dkim` of DMS. The DKIM states and their
  limits are described in [Security](../security/overview.md#dkim-key-staging).
## Mailboxes
| Action | Staged value |
| --- | --- |
| Create | The mailbox exists, with a password. |
| Quota | Target quota in bytes; `0` means no limit. |
| Password | A new password. The manager stores only the hash and shows it in no diff or response. |
| Remove | The mailbox no longer exists. |
The *Quota monitoring* tab of the *Mailboxes* page (`/ui/mailboxes#quota`) shows the used quota per mailbox. It needs the quota master account, see
[First start](../first-start.md#quota-master-account).
## Aliases
An alias, a forwarding, a catch-all (`@domain`) and a regular-expression alias each have a list of target addresses.
*Set* stages new targets; an empty list removes the alias.
