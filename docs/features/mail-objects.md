# Domains, mailboxes and aliases
The pages *Domains*, *Mailboxes* and *Aliases* list what DMS holds and stage changes. A change is written to DMS only
after the plan is confirmed, see [Changes and drift](changes-and-drift.md). The REST API reads these objects
(`/domains`, `/mailboxes`, `/aliases`, `/quotas`, `/dkim/{domain}`) and stages changes through change sets.
## Domains
- *Add* stages a domain as managed.
- *Remove* opens a confirmation dialog. It names the number of mailboxes and aliases that go with the domain. It does not
  say whether mailbox data is deleted: the review shows whether apply deletes or retains it, and DMS stays unchanged
  until apply. After you type
  the domain name, one step stages the removal of the domain, of all its mailboxes and of all its address aliases and
  its catch-all (`@domain`). Either everything is staged or nothing. The set is derived on the server. Changes that
  are staged for objects of the domain but not yet applied are discarded.
  Regular-expression aliases are not removed, because their scope cannot be derived safely; the dialog and the notice
  list those that mention the domain or deliver to it. Aliases of other domains that forward to removed
  addresses stay and are listed as well. Apply removes aliases and mailboxes before the domain. A change set that
  removes a domain without all its mailboxes and aliases is still rejected by the preflight check.
- The domain list is an overview. It has no tabs and shows one row per domain with the columns *Domain*, *DNS*, *DKIM*,
  *SPF*, *TLS* and *Actions*. The row actions are *Edit* (the pencil), *Remove* and *Check DNS*. The pencil opens
  the page of that domain at `/ui/domains/<domain>`, where its *DKIM*, *SPF* and *DMARC* settings are edited in three
  sections in this order. The page needs the permission to check DNS and exists only for a domain DMS lists; a domain
  that is only staged or not yet effective has no pencil. *Back to domains* returns to the list. A staged removal or a staged new domain shows the *Staged* badge next to the domain name. *DNS* is the
  MX record, which must name the mail host of the setup. *DKIM* and *SPF* are the published
  records. *TLS* is the certificate trust assessed during the setup; it is the same for every domain. The
  states use the common words *Correct*, *Missing* and *Mismatch*. The manager looks the records up in the
  background and keeps the answer for 24 hours; until the first answer arrives the cell shows *Analyzing*. A lookup
  that failed or timed out, and a value that was never assessed, show *Unknown*, never *Correct*. The row action
  *Check DNS* looks up one domain again. Looking up DNS needs the permission `operational_action.execute`; without it
  the cells show *Unknown* until a lookup was made by someone who has it.
- While the mail server is not connected, its version is not confirmed or no adapter fits, the list and the domain page show the one shared notice with the title, badge, reason and next step from the readiness
  check (see [troubleshooting](../troubleshooting.md#the-mail-server-is-not-connected)). *Create domain* is disabled and refers to the notice; staging a
  domain or its removal, generating a DKIM key and the DNS checks of a domain are refused on the server as well. A
  failed read of the domain list with a confirmed version is a read error of this page: it shows *Unknown* with the
  reason and no notice.
- Findings of the last lookup (missing, mismatch, `+all`, more than 10 SPF lookups, key differs from the staged key,
  lookup failed) are listed in a disclosure below the list, closed by default. Its summary names the domain
  and the number of findings; with several domains it shows the requested domain, else the first. A DNS match does
  not mean that DMS signs mail or that the
  installation is production ready.
- The SPF builder starts from the cached published SPF record when it parses. The page never queries DNS while it
  loads.
- The *DMARC* section works like the *SPF* section. It judges the TXT record at `_dmarc.<domain>`: *Correct*
  for a single well-formed record that starts with `v=DMARC1` and names a policy, *Missing* when nothing is published,
  *Mismatch* for any other TXT data or several records there, and *Unknown* (or *Analyzing* while a lookup runs) when
  the lookup did not answer. It suggests the monitoring start `v=DMARC1; p=none; rua=mailto:postmaster@<domain>` with
  the record name and copy buttons; the suggestion is open when no record exists and behind a disclosure otherwise. It is
  built from a valid managed domain name alone, and the manager never publishes DNS.
- The *DKIM* section covers the domain of the page. The manager looks up the key itself at
  `<selector>._domainkey.<domain>`. The selector comes from a prepared key, else from the selector DMS reports, else it
  is `mail`. The page never waits for the resolver: it shows the cached result, or *Checking* while a background
  lookup runs, and then *Unknown* if that lookup does not finish. *Check again* looks up the record once more.
- A found key is shown read-only (record name, selector, published record, key type and size) with an automatic
  evaluation: *Correct*, *Mismatch*, *Missing* or *Unknown*, each with its reason. A published record never becomes
  its own expected value: *Correct* means only that the published key equals a public key the manager can read (a
  prepared key). A different key is *Mismatch* ("The published key does not belong to the key on this server"). A
  well-formed key with no readable local key to compare is *Unknown* ("no local key to compare; the published key may
  belong to another server"), never *Correct*; the Domains list shows the same *Unknown*. The productive Rspamd private
  key is not readable by the manager and is never read. A DNS match does not prove that DMS signs mail.
- For *Mismatch* and for *Unknown* with a published key, an Administrator (permission `settings.manage`) gets *Generate
  a new key*. It proposes a new selector (`mail<yyyymm>`, editable and validated, so the
  old record stays valid while DNS propagates) and stages a new RSA 2048 key without touching an existing prepared or
  installed one. The page then shows the new TXT record with copy buttons and *Pending* until DNS shows exactly that
  key; remove the old record after the new key signs. Choosing the current selector needs an explicit acknowledgement
  that signing breaks until DNS and the installed key match. The action is audited as `dkim.regenerate`; private key
  material never appears on the page, in the log or in an API answer. Installing the key and choosing the signing selector
  are not part of this step; if the existing key is still the right one, keep it and publish its record instead.
- When DNS has no key for the domain and none is staged, the *Generate DKIM key* form replaces the evaluation. For an
  Administrator (permission `settings.manage`) it creates an RSA 2048 key for the domain and selector in the staging
  directory; the form says so and states the selector rule (one DNS label of letters, digits and inner hyphens, at
  most 63 characters). Other users see that only an Administrator can generate a key. Only a domain from the mail server's domain list is accepted. Generation is refused when a productive
  key for the pair exists or cannot be ruled out, and an existing prepared key is never replaced. Create productive
  keys with `setup config dkim` of DMS. If the lookup failed (*Unknown*) and nothing is prepared, the form stays behind
  *Generate a new key anyway (RSA 2048)*. Where no generator is shown, a note says why: a key is already published
  (*Correct*; replacing a proven key is not supported), a key is already prepared and DNS is
  *Unknown*, or the DNS check is still running.
- When the productive private key for the domain and selector already exists, an Administrator (permission
  `settings.manage`) is asked whether to *Reuse existing key* or to generate a new key under a new selector. Existence is
  checked with `stat` only; the key is never read. *Reuse* overwrites nothing and is audited as `dkim.reuse`; the DNS
  verdict stays *Correct* only against a readable local public key. Other users get no choice, and the action is refused
  for them.
- A prepared key (a retained file in the manager's staging directory) is the main content of the *DKIM* section. The heading shows
  the selector and domain with the existing *Pending* badge; *Staged* is reserved for change-set items. The page then
  shows, in this order:
    1. "Key prepared, not yet published in DNS", the algorithm and length of the prepared key (read from the key
       itself, so it is shown while DNS is *Missing* and is not assumed to be 2048), and its origin. The origin
       (actor and time) is shown only when the audit trail holds a successful `dkim.key.generate` or `dkim.regenerate` entry for the same
       domain and selector and the user may read the audit trail. Otherwise the page says that the origin is not
       proven, not shown for the role, or unknown because the audit trail could not be read. A retained file alone is
       never presented as an action of the current user or as a pending change.
    2. The TXT record to publish: its name (`<selector>._domainkey.<domain>`) and its value, each in a read-only field
       with a copy button. Where the browser has no Clipboard API (it needs HTTPS or `localhost`), the buttons stay
       hidden and a hint tells the user to select the field text and copy it with the keyboard.
    3. The *DNS check*: the evaluated state (for example *Missing* until the record is published) with its reason and
       *Check DKIM again*.
    4. A *Record details* disclosure: record name, selector and where it comes from (prepared key, reported by DMS or
       default), and, when DNS holds a key, the published record and the published key type and size, listed apart
       from the prepared key. The expected record is listed too, because the prepared key supplies it.
- After generation the page confirms with "DKIM key staged. It is not installed and does not sign mail." A prepared
  key does not sign mail, and the manager does not install keys. When the domain already has an active selector, the
  result names it next to the prepared selector; signing does not switch. A correct DNS record only means that the
  prepared key is published; it never means that signing is active.
- While a key is prepared and its record is *Missing*, the form *Generate a key for another selector* stays visible
  below the DNS check, with an empty selector field. The DKIM states and their limits are described in
  [Security](../security/overview.md#dkim-key-staging).

## Mailboxes
| Action | Staged value |
| --- | --- |
| Create | The mailbox exists, with a password. |
| Quota | Target quota in bytes; `0` means no limit. |
| Password | A new password. The manager stores only the hash and shows it in no diff or response. |
| Remove | The mailbox no longer exists. |
The *Quota monitoring* tab of the *Mailboxes* page (`/ui/mailboxes#quota`) shows the used quota per mailbox. It needs the quota master account, see
[Installation](../getting-started/installation.md#quota-master-account).

The *Storage usage* column of the mailbox list reads the same quota snapshot. A value shows in KiB, MiB or GiB, *Analyzing* while the
first read runs, and *n/a* when it is not a number. A mailbox without a quota limit has no usage in the mail server's answer: its
*Status* in *Quota monitoring* is *Disabled* ("No quota limit set; the mail server reports no usage"), never *Unknown* or zero, and
*Limit* and *Share* read *n/a*. A mailbox with a
limit whose read fails stays *Unknown* with the reason.
While the mail server is not connected or its version is not confirmed, the *Mailboxes* page and the mailbox creation page show the
shared notice (title, badge, reason and next step come from Readiness) in place of the list, the *Quota monitoring* tab and the form.
*Create mailbox* is disabled and described by the notice, and every stage action is refused on the server. A failed read with a
confirmed version shows *Unknown* with the reason and no notice. A quota refresh that failed after an earlier read keeps its
values with an *Unknown* badge and the time of the last measurement.
## Aliases
An alias, a forwarding, a catch-all (`@domain`) and a regular-expression alias each have a list of target addresses.
*Create alias* opens a form for the source, type and recipients. *Stage changes* adds the change for review and apply.
*Stage removal* in the alias list stages deletion of an existing alias.

While the mail server is not connected or its version is not confirmed, the *Aliases* page and the alias creation page show the
shared notice (title, badge, reason and next step come from Readiness) in place of the list and the form. *Create alias* is
disabled and described by the notice, and staging or removing an alias is refused on the server. A failed read with a
confirmed version shows *Unknown* with the reason and no notice.

## DKIM key installation and signing selector

A generated DKIM key is staged in the manager first. An administrator installs it with **Install key and reload Rspamd**. The privileged executor writes `rspamd/dkim/<domain>-<selector>.private` (owner `_rspamd`, mode `0600`) and the readable public record `<domain>-<selector>.public.dns.txt` next to it, then reloads Rspamd. An installed key is never replaced. Installing does not choose the selector.

The **Signing selector** dropdown lists only selectors that have a key on this server. The choice is written to `rspamd/dkim_selectors.map` through the executor and audited. The state stays *Pending* until DNS is *Correct* and a check sees signatures; no such signature check exists yet, so nothing is shown as *Active*, and `dkim_status` stays `unverified`.

Known limit: a key that is staged only under another selector shows "no local key" on the dashboard until the Domains check has run.
