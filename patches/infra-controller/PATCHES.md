# Patches for infra-controller

`components/infra-controller` is in **patch state** — the submodule points to
`https://github.com/rh-ecosystem-edge/infra-controller` at tag `v2.4.0-ocp3`
(commit `083224ab8`), which is `v2.4.0-ocp2` plus one additional patch.

`v2.4.0-ocp2` is built on `dsx-ai-factory/infra-controller@v2.4.0` (via
`v2.4.0-pr`, including its stream of upstream `patch(v2.4): ...` backport
commits) plus two carried-forward integration commits:

- `2265e945a` — "Integrate OpenShift NICo and external DPF for RH next" (the
  same change as `041e5b44b`, previously tracked at `v2.5.0-pr-ocp-v1`,
  re-applied onto this base): OpenShift Helm/securityContext compatibility
  fixes, PostgreSQL TLS support, external DPF/capability-selector
  integration, the hosted OpenShift DPU agent chart, and new OpenShift Helm
  value presets.
- `2fdd89168` — "feat(nico-pxe): add fixPermissions flag for restricted SCC
  compatibility".

`watch-upstream.yml` monitors `dsx-ai-factory/infra-controller` for a new
release tag and opens a PR when one is detected.

## Active patches (1 commit, not yet submitted upstream)

| Commit | Summary |
|--------|---------|
| `083224ab8` | fix(helm/nico-dhcp): emit subnet4[].id for Kea 3.0 compatibility (cherry-picked from `5b5089df0`) |

Kea 3.0+ — what this repo's `nico-dhcp` image actually ships, built from
ISC's `kea-3-0` package repo (see
`docker/infra-controller/Dockerfile.infra-controller-core`) — requires an
explicit `id` per `subnet4` entry. The upstream chart template never emits
one, since upstream's own image still uses Kea 2.x, which auto-assigns it
silently. Without this patch, `kea-dhcp4` fails to start with
`DHCP4_INIT_FAIL ... subnet configuration failed: missing parameter 'id'`.

- **Fork tag**: `rh-ecosystem-edge/infra-controller@v2.4.0-ocp3`
- **Upstream tracking**: a more complete fix for the same problem exists on
  an open PR against the fork, `pull-request/9107` ("feat(dhcp): migrate to
  Kea 3.0 LTS", closes #8084). It requires an explicit `id` on every subnet
  whenever there's more than one — failing the render instead of silently
  auto-numbering — and bundles the rest of the Kea 3.0.5 LTS migration (hook
  library path, threading/lease-caching settings, stricter null handling).
  Not yet merged into `origin/stable`. When it lands, drop this patch in
  favor of it rather than carrying both.

## Resolving

1. Submit the `subnet4[].id` fix upstream to `dsx-ai-factory/infra-controller`
   if it doesn't already overlap with PR #9107's scope above.
2. When merged and a new release tag is available (or when PR #9107 lands
   and supersedes this patch), merge the `watch-upstream.yml` PR.
3. Delete this file and `patches/infra-controller/`.
4. Remove `"components/infra-controller"` from `matchDepNames` in `renovate.json`.
