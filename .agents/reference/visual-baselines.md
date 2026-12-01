# Visual reference images (DMS-GATE-005)

Reference images of the visual layer (`tests/layout/browser/visual/`) are accepted only after a human reviewed the view. CI never writes or updates them: no workflow, composite action, script in `tools/`, `package.json` script or Playwright config setting may pass `--update-snapshots`, `-u` or a writing `updateSnapshots` value. `tools/check_visual_baselines.py` checks this in the `frontend` job.

## Where the layer runs

- The visual layer runs on Chromium only. The CI job leaves `visual/` out for Firefox and WebKit, and `tools/browser_shards.py` fails the browser gate when the layer did not execute on Chromium, was skipped, or executed on another engine.
- Functional specs and `design-contract/` run on Chromium, Firefox and WebKit.
- CI runs on `ubuntu-24.04`. Reference images carry the platform in their file name, so create and review them on Linux with the browser build the lockfile pins.

## Update a reference image locally

Deliberate, one layer, one engine. It is not an npm script and no default command, so nothing runs it by accident.

```bash
DMS_MANAGER_BROWSERS=chromium tools/run-limited.sh npx playwright test tests/layout/browser/visual --project=chromium --update-snapshots
```

Then:

1. Open every changed image and compare it with the previous one. Commit only views a human accepted as correct.
2. Run the layer again without `--update-snapshots`; it must pass.
3. Describe in the change why the view changed (a design contract change, not a flaky render).

A missing or changed image fails the run without `--update-snapshots`. Never regenerate an image to make a red run green.
