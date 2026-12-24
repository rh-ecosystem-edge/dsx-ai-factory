# Checking for drift after a submodule bump

This complements `CONTRIBUTING.md`'s "Updating a submodule" section, which
covers the git mechanics of a bump. This doc covers what to re-verify
afterward — specifically for components where we maintain artifacts that
duplicate (rather than consume as-is) something from upstream: a Dockerfile we
wrote ourselves (because upstream has none, or because we swapped its base
images for UBI), or a Helm values overlay that depends on specific keys
upstream's chart exposes.

Those artifacts are not generated from the submodule — they were hand-written
against one specific upstream commit. A routine tag bump can silently
invalidate them: a new image appears with no Dockerfile, a `ko` module's
build flags change, a values key we set gets renamed, a template we rely on
staying generic re-hardcodes something. None of this fails loudly — the chart
still renders, the build still runs, and it ships broken or stale.

Applies to any component in `components/`, not just one. As of this writing,
NVSentinel is the component with the most exposure (29 images, most without
an upstream Dockerfile, several `ko`-built) — used below as the worked
example, but the procedure is generic.

## What can drift

1. **Image inventory** — images added, removed, or renamed in the chart's
   `values.yaml` files.
2. **Build recipe, for images we rebuild ourselves:**
   - Images we ported from an **upstream Dockerfile** (swapped base images for
     UBI): upstream's Dockerfile itself can change — build args, build
     stages, a new file it copies in, a bumped language runtime version.
   - Images with **no upstream Dockerfile**, built upstream via `ko` (see
     `.ko.yaml` at the submodule root, if the component has one): the `dir`,
     `main`, `ldflags`, and `env` (e.g. `CGO_ENABLED`) for that module's `id:`
     entry can change, and the module can pick up a new sibling-module
     dependency via a new `replace` directive in its `go.mod`.
   - **Toolchain version** — the `go <X.Y>` directive in the relevant
     `go.mod` (or language-equivalent for non-Go images) can outpace the
     builder image tag we pinned (e.g. `ubi10/go-toolset:latest` tracks
     latest regardless, but a pinned digest would not).
3. **Values-overlay drift** — any value our environment-specific overlay sets
   (e.g. an OpenShift overlay setting `global.seLinuxOptions`, a `platform:`
   passthrough, a feature flag like `usePerconaOperator`) can be renamed,
   restructured, or have its default behavior changed upstream.
4. **Template regressions** — a field we currently get "for free" via an
   existing values passthrough could get re-hardcoded upstream in a later
   version (rare, but it's exactly the kind of thing that fails silently).

## Procedure

Run this whenever bumping a component that has any of: a `docker/<component>/`
Dockerfile we maintain, a `.tekton/<image>-*.yaml` pair, or a values overlay
file (`charts/<component>/values-*.yaml` or similar) that depends on specific
upstream keys.

1. **Identify the range.**
   ```bash
   OLD=$(git log -1 --format=%H -- components/<component> HEAD~1)  # or the known prior tag
   NEW=<new-tag>
   ```

2. **Diff the image inventory.** Re-run the same grep both before and after
   checking out the new tag, diff the two lists:
   ```bash
   cd components/<component>
   git checkout <old-tag>
   grep -rhoE "ghcr\.io/<org>/<component>/[a-zA-Z0-9_-]+" <chart-path> | sort -u > /tmp/images-old.txt
   git checkout <new-tag>
   grep -rhoE "ghcr\.io/<org>/<component>/[a-zA-Z0-9_-]+" <chart-path> | sort -u > /tmp/images-new.txt
   diff /tmp/images-old.txt /tmp/images-new.txt
   ```
   Anything added needs a Dockerfile + `.tekton/` pair before it can be
   enabled in our overlay. Anything removed means an orphaned
   `docker/<component>/Dockerfile.<name>` and `.tekton/` pair to delete.

3. **Diff build recipes for images we maintain.**
   - Dockerfile-derived: `git diff <old-tag>..<new-tag> -- <upstream-Dockerfile-path>`
     for each image we ported. Check if our `docker/<component>/Dockerfile.<name>`
     still matches the shape of the current upstream one (same build stages,
     same files copied in, same build args) — not byte-for-byte, since ours
     uses UBI base images, but structurally.
   - `ko`-derived: `git diff <old-tag>..<new-tag> -- .ko.yaml` — look for
     changes to the `id:` entries we've ported. Also check
     `git diff <old-tag>..<new-tag> -- <module-dir>/go.mod` for new `replace`
     directives (a new sibling-module dependency means a new `COPY` line
     needed in our Dockerfile) and for a bumped `go` version line.

4. **Re-render the overlay against the new tag and diff the output.**
   ```bash
   helm template test <chart-path> --include-crds \
     --set <every value our overlay sets> \
     > /tmp/rendered-new.yaml
   diff /tmp/rendered-old.yaml /tmp/rendered-new.yaml
   ```
   At minimum, grep the new render for each key field our overlay depends on
   (e.g. `seLinuxOptions`, `platform:`, the SCC-adjacent fields) to confirm
   they still appear where expected — this is the same spot-check technique
   used to confirm `global.seLinuxOptions` and the Percona `platform:`
   passthrough both still worked when NVSentinel was bumped to `v1.35.0`.

5. **Update and re-test.** Fix whatever drifted (new Dockerfile, updated
   `COPY`/build args, adjusted overlay values), run `build.yml`'s local
   equivalent, and record what changed in the bump's commit message.

## Doing this with an AI agent

Steps 2–4 are mostly mechanical diffing with some judgment calls (is this
`ldflags` change meaningful? does this new dependency need a new `COPY` line?)
— a reasonable task to hand to an agent rather than doing by hand every time.
Prompt template for a fresh session:

```
We're bumping components/<component> from <old-tag> to <new-tag> in this repo.
We maintain our own Dockerfiles under docker/<component>/ for images that either
have no upstream Dockerfile (ko-built, see .ko.yaml in the submodule) or where we
swapped upstream's base images for UBI. We also maintain a values overlay at
<path> that depends on specific upstream value keys.

Compare <old-tag> and <new-tag> of the submodule and report:
1. Images added to or removed from the Helm chart's values.yaml files.
2. For each image we have a Dockerfile for: whether its build recipe (upstream
   Dockerfile, or its .ko.yaml entry + go.mod) changed in a way that affects our
   Dockerfile — new build steps, new sibling-module dependencies, changed ldflags,
   changed Go version.
3. For each value key our overlay sets: whether it still exists and still
   renders the same way (use `helm template --include-crds --set ...` and diff
   against the previous tag).
Don't fix anything yet — report findings first.
```

This mirrors the manual process used to validate the NVSentinel `v1.26.0` →
`v1.35.0` bump in this repo.
