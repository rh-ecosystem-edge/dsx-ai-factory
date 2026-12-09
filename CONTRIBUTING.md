# Contributing

## Repository layout

```
components/   Git submodules, one per NVIDIA component (pinned to release tags)
charts/       Helm charts, one subdirectory per component
docs/         Hugo documentation site
patches/      Temporary patches pending upstream merge, one subdirectory per component
scripts/      Build, release, and submodule update helpers
.github/
  workflows/  CI/CD pipelines
```

## Git workflow

### Upstream-first policy

We adopt upstream code as-is whenever possible. When a change is needed:

1. Open an issue and pull request in the upstream project.
2. While the PR is pending, maintain a fork and apply the change as a patch under
   `patches/<component>/`.
3. Once the upstream PR merges, remove the patch and update the submodule pin to a
   release tag that includes the fix.

### Entering patch state

When a fix is needed before it lands upstream:

1. Open an issue and PR in the upstream project.
2. Point the submodule to your fork branch:
   ```bash
   git -C components/<component> remote add fork https://github.com/<org>/<fork>
   git -C components/<component> fetch fork
   git -C components/<component> checkout fork/<branch>
   git add components/<component>
   git commit -s -m "components/<component>: point to fork pending upstream PR"
   ```
3. Export the patch and document it:
   ```bash
   mkdir -p patches/<component>
   git -C components/<component> format-patch -1 <commit> -o ../../patches/<component>/
   cp patches/PATCHES.md.template patches/<component>/PATCHES.md
   # Edit patches/<component>/PATCHES.md to fill in the upstream PR URL and description
   git add patches/<component>/
   git commit -s -m "patches/<component>: track <NNN>-description"
   ```
4. Disable Renovate for this submodule by adding `"components/<component>"` to
   the `matchDepNames` list in the patch-state rule in `renovate.json`:
   ```bash
   # Edit renovate.json: add "components/<component>" to the disabled matchDepNames array
   git add renovate.json
   git commit -s -m "renovate: disable <component> while in patch state"
   ```

`watch-upstream.yml` will now monitor the upstream repo weekly and open a PR
when a new release tag appears that may include the fix.

### Resolving a patch

When `watch-upstream.yml` opens a patch-resolution PR:

1. Verify all patches in `patches/<component>/PATCHES.md` are included in the
   new upstream tag (check upstream PR merge status).
2. Merge the resolution PR.
3. Remove the patch files:
   ```bash
   rm -rf patches/<component>/
   git add patches/<component>/
   git commit -s -m "patches/<component>: resolved in <upstream-tag>"
   ```
4. Re-enable Renovate by removing `"components/<component>"` from `matchDepNames`
   in `renovate.json`.

### Updating a submodule (normal state)

Renovate opens update PRs automatically. To update manually:

```bash
git -C components/<component> fetch --tags
git -C components/<component> checkout <new-tag>
git -C components/<component> submodule update --init --recursive
git add components/<component>
git commit -s -m "components/<component>: update to <new-tag>"
```

If this component has a Dockerfile we maintain ourselves (`docker/<component>/`)
or a values overlay depending on specific upstream keys, also run the
drift check in `DRIFT-CHECKLIST.md` before merging the bump.

### Release branches

Releases follow the `YY.MM` naming convention (e.g., `26.10`). Each release branch is
cut from `main` and tagged as `vYY.MM.0`, `vYY.MM.1`, etc. for patch releases.

```
main          development, tracks latest upstream releases
YY.MM         Red Hat release branch (e.g., 26.10)
vYY.MM.0      release tag on the release branch
```

Cherry-pick policy: fixes land on `main` first, then are cherry-picked onto the active
release branch.

## Commit requirements

- All commits must be signed off: `git commit -s`
- Follow the `<scope>: <summary>` commit message style, where `<scope>` is the component
  name or area (e.g., `components/nico`, `charts`, `docs`, `ci`).

## Helm charts

The `charts/dsx-ai-factory/` umbrella chart depends on component charts
published as OCI artifacts to GHCR by the release pipeline. To work with
the chart locally before a release has been published, push the component
charts manually:

```bash
helm registry login ghcr.io -u <github-user> -p <token>
for path in \
  components/infra-controller/helm \
  components/infra-controller/helm/rest/nico-rest \
  components/nv-rms/helm; do
  helm dependency build "$path" 2>/dev/null || true
  pkg=$(helm package "$path" --destination /tmp/ | awk '{print $NF}')
  helm push "$pkg" oci://ghcr.io/rh-ecosystem-edge/dsx-ai-factory/charts
done
helm dependency update charts/dsx-ai-factory/
```

## PXE boot artifacts

NICo's PXE boot chain uses four boot blobs. The three RHEL 10-based ones are
built in this repository with [mkosi](https://github.com/systemd/mkosi) as
**downstream-only profiles** — the upstream `components/infra-controller`
submodule is never modified. They replace the upstream Ubuntu-based profiles.

| Artifact | Source | Type |
|----------|--------|------|
| `ipxe.efi` | compiled from `components/infra-controller/pxe/ipxe/` | NICo-patched iPXE EFI binary |
| `qcow-imager.efi` | `scripts/pxe/mkosi.profiles/qcow-imager-rhel10-x86_64/` | RHEL 10 UKI running `scripts/pxe/disk_imaging.sh` |
| `scout.efi` | `scripts/pxe/mkosi.profiles/scout-rhel10-loader-x86_64/` | RHEL 10 UKI (Scout loader) |
| `scout.squashfs` | `scripts/pxe/mkosi.profiles/scout-rhel10-oss-x86_64/` | RHEL 10 rootfs with `forge-scout` at `/opt/forge/` |

Everything is assembled by the multi-stage
`docker/infra-controller/Dockerfile.infra-controller-pxe`, which bakes all four
blobs into a self-contained image at `/forge-boot-artifacts/blobs/internal/x86_64/`.

### Constraints

- **Kernel pinning** — all three RHEL profiles must use the same pinned kernel
  (`kernel-core-6.12.0-211.64.1.el10_2` at the time of writing). Update them
  together.
- **RHSM entitlements** — every build stage registers with subscription-manager
  using an RHSM organization ID and activation key with RHEL 10 entitlements.
  Subscription certificates are extracted at build time and injected into mkosi
  via `SandboxTrees` (`../rhsm-certs`, `../gpg-keys` relative to each profile);
  these directories are created by the Docker build and are not committed.
- **dnf5** — mkosi uses a `mkosi-dnf5` wrapper script (see the Dockerfile).
  `scripts/pxe/pkgmngr-config/etc/dnf/dnf.conf` is injected via
  `PackageManagerTrees` because dnf5 needs `optional_metadata_types=filelists`
  for full dependency resolution.

### Building locally

The mkosi stages need mount-namespace privileges, so the container build must
run `--privileged` (from the repository root, with submodules initialized):

```bash
git submodule update --init --recursive

# mktemp -d creates a private (0700) directory so the credentials are not
# readable by other local users; remove it once the build is done.
secrets_dir=$(mktemp -d)
printf '%s' "$RHSM_ORG" > "$secrets_dir/rhsm_org"
printf '%s' "$RHSM_ACTIVATIONKEY" > "$secrets_dir/rhsm_activationkey"

podman build --privileged \
  -f docker/infra-controller/Dockerfile.infra-controller-pxe \
  --secret id=rhsm_org,src="$secrets_dir/rhsm_org" \
  --secret id=rhsm_activationkey,src="$secrets_dir/rhsm_activationkey" \
  .

rm -rf "$secrets_dir"
```

The same build runs in CI on pull requests (`build.yml`, `build-pxe-image` job)
but is best-effort there: GitHub-hosted runners cannot run privileged
containers, so the job is `continue-on-error` until a self-hosted privileged
runner is available.

### Releasing `infra-controller-pxe` (manual)

`release.yml` **excludes** `infra-controller-pxe` from the publish matrix
because of the privileged-runner requirement. For each release, build and push
it manually from a privileged machine — **from a fresh clone of the release
tag** (see below), not a working copy of `main` — tagging it the same way
the release pipeline tags the other images:

```bash
(
# VERSION = the infra-controller version for this release (see the "versions"
# job in release.yml), e.g. v2.2.0-rh.1; TAG = the vYY.MM.N release tag being
# published; BRANCH = the YY.MM release branch (used only as an image tag)
VERSION=<component-version>
TAG=<vYY.MM.N>
BRANCH=<YY.MM>

# Build from a fresh clone of the release tag — never from a working copy of
# main, and never from an existing checkout, which may be stale or dirty. A
# fresh clone guarantees the image matches the tag it is pushed under; set -e
# stops the procedure before anything is pushed if any step fails. The
# subshell keeps the cd local and makes the EXIT trap remove the workdir as
# soon as the procedure finishes.
set -e
workdir=$(mktemp -d)   # private (0700): the clone and credentials never leave it
trap 'rm -rf "$workdir"' EXIT
git clone --branch "$TAG" --recurse-submodules \
  https://github.com/rh-ecosystem-edge/dsx-ai-factory.git "$workdir/repo"
cd "$workdir/repo"

printf '%s' "$RHSM_ORG" > "$workdir/rhsm_org"
printf '%s' "$RHSM_ACTIVATIONKEY" > "$workdir/rhsm_activationkey"

podman build --privileged \
  --build-arg VERSION="$VERSION" \
  --secret id=rhsm_org,src="$workdir/rhsm_org" \
  --secret id=rhsm_activationkey,src="$workdir/rhsm_activationkey" \
  -t ghcr.io/rh-ecosystem-edge/dsx-ai-factory/infra-controller-pxe:"$VERSION" \
  -f docker/infra-controller/Dockerfile.infra-controller-pxe \
  .

podman push ghcr.io/rh-ecosystem-edge/dsx-ai-factory/infra-controller-pxe:"$VERSION"
# Also push the branch tag and latest, matching the release pipeline:
podman tag ghcr.io/rh-ecosystem-edge/dsx-ai-factory/infra-controller-pxe:"$VERSION" \
  ghcr.io/rh-ecosystem-edge/dsx-ai-factory/infra-controller-pxe:"$BRANCH"
podman tag ghcr.io/rh-ecosystem-edge/dsx-ai-factory/infra-controller-pxe:"$VERSION" \
  ghcr.io/rh-ecosystem-edge/dsx-ai-factory/infra-controller-pxe:latest
podman push ghcr.io/rh-ecosystem-edge/dsx-ai-factory/infra-controller-pxe:"$BRANCH"
podman push ghcr.io/rh-ecosystem-edge/dsx-ai-factory/infra-controller-pxe:latest
)
```

## CI pipelines

| Workflow | Trigger | Purpose |
|----------|---------|---------|
| `watch-upstream.yml` | Weekly (Monday 08:00 UTC) | Opens a PR when an upstream tag advances past a patch-state fork |
| `watch-base-image.yml` | Daily | Auto-commits a UBI digest bump when the base image changes |
| `build.yml` | Pull request | Builds container images, lints Helm charts |
| `release.yml` | Push to `YY.MM` branch | Publishes images to GHCR, deploys Hugo docs |

Renovate opens submodule update PRs automatically for components in normal state (not in patch state).

`infra-controller-pxe` (which contains the RHEL 10 boot artifacts) is **not**
published by `release.yml` — it requires a privileged build host. See
[PXE boot artifacts](#pxe-boot-artifacts) above for the manual release procedure.
