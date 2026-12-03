## [Unreleased]
- `Changed` `dms-prepare` refuses an existing session or backup key with a mode other than `0400`, `0600` or `0440` (for example `0644`) and names the `chmod` command. Existing installations with such keys stop at the next `docker compose up` until the mode is corrected; no key is changed or rotated.
## [0.2.0] - 2026-12-01
- tbd

<details markdown="1">
<summary>Previous versions...</summary>

## [0.1.0] - 2026-11-29
- `New` Initial release of the project

</details>
