# docs

User documentation, built with Zensical from the root `zensical.toml` and published by
`.github/workflows/04-docs-build.yml`.

- Add every new page to `nav`; a strict build fails on broken links and anchors.
- `changelog.md` and `license.md` are generated from the root `CHANGELOG.md` and `LICENSE`. Never create or commit them
  here.
- Keep statements true to the code; no ADR or architecture content.

## Local strict build

Run from the repository root. It builds a temporary copy, as the workflow does:

```bash
out="$(mktemp -d)"
cp -a zensical.toml docs "$out/"
{ printf '# Changelog\n\n'; sed 's#](docs/#](#g' CHANGELOG.md; } > "$out/docs/changelog.md"
{ printf '# License\n\n```text\n'; cat LICENSE; printf '```\n'; } > "$out/docs/license.md"
uv run --isolated --no-project --with zensical==0.1.6 zensical build --config-file "$out/zensical.toml" --strict --clean
```
