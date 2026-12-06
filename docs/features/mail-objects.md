# Domains, mailboxes and aliases
The pages *Domains*, *Mailboxes* and *Aliases* list what DMS holds and stage changes. A change is written to DMS only
after the plan is confirmed, see [Changes and drift](changes-and-drift.md). The REST API reads these objects
(`/domains`, `/mailboxes`, `/aliases`, `/quotas`, `/dkim/{domain}`) and stages changes through change sets.
## Domains
- *Add* stages a domain as managed.
- *Remove* opens a confirmation dialog. It names the number of mailboxes and aliases that go with the domain and says
  that mailbox data is removed from the DMS when the changes are applied and cannot be undone afterwards. After you type
  the domain name, one step stages the removal of the domain, of all its mailboxes and of all its address aliases and
  its catch-all (`@domain`). Either everything is staged or nothing. The set is derived on the server. Changes that
  are staged for objects of the domain but not yet applied are discarded.
  Regular-expression aliases are not removed, because their scope cannot be derived safely; the dialog and the notice
  list those that mention the domain or deliver to it. Aliases of other domains that forward to removed
  addresses stay and are listed as well. Apply removes aliases and mailboxes before the domain. A change set that
  removes a domain without all its mailboxes and aliases is still rejected by the preflight check.
- The domain list shows one row per domain with the columns *Domain*, *DNS*, *DKIM*, *SPF*, *TLS*, *Change* and
  *Actions*. *DNS* is the MX record, which must name the mail host of the setup. *DKIM* and *SPF* are the published
  records. *TLS* is the certificate trust assessed during the setup; it is the same for every domain. The
  states use the common words *Correct*, *Missing* and *Mismatch*. The manager looks the records up in the
  background and keeps the answer for 24 hours; until the first answer arrives the cell shows *Analyzing*. A lookup
  that failed or timed out, and a value that was never assessed, show *Unknown*, never *Correct*. The row action
  *Check DNS* looks up one domain again. Looking up DNS needs the permission `operational_action.execute`; without it
  the cells show *Unknown* until a lookup was made by someone who has it.
- Findings of the last lookup (missing, mismatch, `+all`, more than 10 SPF lookups, key differs from the staged key,
  lookup failed) appear as warnings below the list. A DNS match does not mean that DMS signs mail or that the
  installation is production ready.
- The SPF builder starts from the cached published SPF record when it parses. The page never queries DNS while it
  loads.
- The *DKIM* tab works for one domain at a time. The domain is preselected: the first managed domain, or the one chosen
  in the domain list (shown only when there are several). The manager looks up the key itself at
  `<selector>._domainkey.<domain>`. The selector comes from a staged key, else from the selector DMS reports, else it
  is `mail`. The page never waits for the resolver: it shows the cached result, or *Checking* while a background
  lookup runs, and then *Unknown* if that lookup does not finish. *Check again* looks up the record once more.
- A found key is shown read-only (record name, selector, published record, key type and size) with an automatic
  evaluation: *Correct*, *Mismatch*, *Missing* or *Unknown*, each with its reason. An expected record exists only when
  a staged key supplies it; a published record never becomes the expected value, so without a staged key *Correct* means
  that a well-formed key is published. A DNS match does not prove that DMS signs mail.
- When DNS has no key for the domain, the *Generate DKIM key* form replaces the evaluation. For an Administrator
  (permission `settings.manage`) it creates an RSA 2048 key for the domain and selector in the staging directory and
  shows the public DNS TXT record (`<selector>._domainkey.<domain>` and its value) to copy. The page shows
  "Key generated in staging only. This key is not installed and is not used for signing. Existing active selectors remain unchanged." A staged key does not sign mail, and the
  manager does not install keys. Only a domain from the mail server's domain list is accepted. Generation is refused
  when a productive key for the pair exists or cannot be ruled out, and an existing staged key is never replaced. When
  the domain already has an active selector, the result names it next to the staged selector; signing does not switch.
  Create productive keys with `setup config dkim` of DMS. If the lookup failed (*Unknown*), the form stays behind
  *Generate a new key anyway*, and it is not offered when a key is already staged; a staged key that is not yet
  published is shown with its TXT record instead. The DKIM states and their limits are described in
  [Security](../security/overview.md#dkim-key-staging).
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
*Create alias* opens a form for the source, type and recipients. *Stage changes* adds the change for review and apply.
*Stage removal* in the alias list stages deletion of an existing alias.
