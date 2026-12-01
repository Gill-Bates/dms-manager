# Adding a reviewed DMS release

The operator declares the DMS version and image digest in `DMS_MANAGER_DMS_VERSION` and `DMS_MANAGER_DMS_IMAGE_DIGEST`. The manager does not identify the release itself: IMAP and SMTP behavior probes only check that the declaration is plausible. A missing, unreviewed, mismatched, or unresponsive declaration keeps the real adapter's writes locked.

To add a release, update the matching adapter registration and reviewed version/digest pair in `app/adapters/registry.py` and `app/adapters/version_declaration.py`. Add the same pinned digest to `tools/integration-gate/run.sh` and `docker/docker-compose.yml`; add the gate result and capability evidence under `.agents/contracts/integration/`; update adapter contracts only for capabilities the gate supports. Keep previous gate results unchanged.

The compatibility chain is enforced by `tests/adapters/test_compatibility_chain.py`, including exact adapter selection, lockout without a reviewed pair, digest agreement with the gate, and presence of per-release gate and adapter-contract artifacts. Probe behavior is covered by `tests/adapters/test_version_declaration.py`.
