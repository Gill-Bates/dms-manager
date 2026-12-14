# Test rules

Run project Python commands with `uv`. Start heavy suites, including Playwright, through [`tools/run-limited.sh`](../tools/run-limited.sh). Keep browser regression checks in the existing spec that owns the behavior.

## Browser engines in parallel
`tools/run-browser-engines.sh [--engines a,b] [--jobs N] [-- playwright args]` runs one Playwright process per engine, each through `tools/run-limited.sh` on its own port range (`--base-port`, step 100). Concurrency never exceeds the wrapper's slots (`node tools/test-budget.mjs`); with two slots, two engines run together and the third follows. Logs go to a directory below `/tmp`; use `--dry-run` to see the planned commands.
## Dashboard viewport fit

The dashboard must fit between its heading and footer at 1440×900, including when chart and quota tiles are empty or unavailable. Browser tests measure the grid against `.page-content` and check document overflow; a screenshot alone does not prove fit.

Check a normal and short desktop viewport on fresh load and after live resize, with populated and empty or unavailable tile content. Verify automatic fitting does not alter the saved layout and entering edit mode restores saved placements and manual sizes.

At smaller viewports, high zoom, or with content that cannot fit legibly, allow scrolling. Keep all content readable and reachable; do not clip or overlap it to force the dashboard into the viewport.

Keep these checks in [`layout/browser/dashboard.spec.mjs`](layout/browser/dashboard.spec.mjs). Use the installed browser matrix and the repository test wrapper.
