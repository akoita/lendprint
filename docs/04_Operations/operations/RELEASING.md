# Release runbook

How the owner cuts a versioned release of Lendprint: a GitHub Release with the
contract ABIs attached. It deploys nothing.

**State of this procedure:** it describes `.github/workflows/release.yml` as written.
The repository holds only `v0.0.0-dev.*` tags as of 2026-11-28, so this procedure has
not been exercised end to end. Treat the first run as a rehearsal and correct this page
from what happens.

## Purpose and safety boundary

- Only the owner starts a release. An agent prepares it and stops for approval
  (AGENTS.md, "Data and safety rules").
- **Start the release with `workflow_dispatch`**, not a hand-pushed `v*` tag, so the
  version and the pre-release flag are explicit inputs.
- A release publishes build outputs. No workflow deploys contracts or images.

## Preconditions

1. You are on `main`, up to date, with a clean tree.
2. CI is green on the commit you release, and the last `contracts-nightly.yml` run passed.
3. `make check-all` passes locally.
4. `docs/features/README.md` matches what the release contains.
5. You chose the version, `vMAJOR.MINOR.PATCH`, and no tag with that name exists:

```bash
git fetch --tags origin
git tag --list 'v[0-9]*' --sort=-v:refname | head -5
```

## Procedure

1. Start the workflow from `main` (replace the version):

   ```bash
   gh workflow run release.yml --ref main -f version=v0.1.0 -f prerelease=true
   ```

   Use `prerelease=true` until the contracts have an external audit.
2. Watch it:

   ```bash
   gh run watch "$(gh run list --workflow release.yml --limit 1 --json databaseId --jq '.[0].databaseId')"
   ```

   Three jobs run: `Prepare Release` builds the notes from commit subjects since the
   previous tag, `Build Contracts` builds and tests the contracts and extracts ABIs, and
   `Create Release` zips the ABIs and publishes. There is no web app.

## Verification

```bash
gh release view v0.1.0 --json tagName,isPrerelease,assets --jq '{tagName, isPrerelease, assets: [.assets[].name]}'
```

Expected: the tag you chose and one asset, `lendprint-v0.1.0.zip`. Download it and
check that it holds `abis/`.

## Rollback

A release is a tag and a GitHub Release, so removing both undoes it:

```bash
gh release delete v0.1.0 --cleanup-tag --yes
```

Nothing else changes state.

## Known gaps

| Gap | Effect |
| --- | --- |
| The ABI step lists contract names that may not exist in `contracts/out` and ignores misses | The `abis/` folder can be incomplete without failing the job |
| The release has no SBOM, signature or build provenance | A consumer cannot verify the artifact (toolkit `security-supply-chain`, pass 3) |

## Escalation

Stop and ask the owner when a job fails after `Create Release` started, or when the asset list differs from the expected one.
