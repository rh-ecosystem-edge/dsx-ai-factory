# LaunchPad GB300 NVL72 — NICo + DPF Zero Trust Deployment Guide

Deployment procedure and manual steps for running NICo with DPF Zero Trust
DPU provisioning on the LaunchPad GB300 NVL72 environment (tray-6/tray-7,
real BlueField-3 hardware). Covers what's automated, what needs a human,
and every workaround required to get there — written after first reaching
all 4 DPU services `Ready`/`Success` on 2026-11-26.

---

## Architecture summary

NICo owns DPU provisioning instead of DPF (`[dpf] enabled = true` in NICo's
site config). DPF still owns the platform (operator, HostedControlPlane),
but reconciles whatever `DPUDeployment`/`DPUFlavor`/`DPUServiceTemplate`
objects NICo creates, rather than creating its own. This requires
`NICO_ENABLED=true` on the openshift-dpf automation side too, so DPF doesn't
create a competing deployment.

4 DPU-side services are mandatory and run **on the DPU itself**:
`nico-dpu-agent`, `nico-dhcp-server`, `nico-fmds`, `nico-otelcol`. These are
**not** part of NICo's normal chart set — they ship via DPF's
`DPUServiceTemplate` mechanism, configured per-service in
`charts/values/generated/nico-core-launchpad.yaml` under
`[dpf.services.<name>]`.

DPF's `DPUServiceTemplate` CRD requires `spec.helmChart.source.repoURL` to
start with `https://` or `oci://` (**not** `http://` — rejected at
Kubernetes admission time), and has **no** field for custom CA trust or
registry credentials. The default NGC registries
(`helm.ngc.nvidia.com/.../carbide-dev`, `nvcr.io/.../carbide-dev`) return
HTTP 403 without an entitlement this environment doesn't have, so the 4
charts and their images need a different, reachable source.

**Chart source:** `oci://ghcr.io/szigmon/nico-dpf-fixed-charts` — public
GHCR packages, one per service, real CA-trusted TLS. See
[Why GHCR, not quay or a self-hosted repo](#why-ghcr-not-quay-or-a-self-hosted-repo)
below for why.

**Image source:** `quay.io/szigmon/nico` (multiple services share one repo,
distinguished by tag) — these are pre-built, already-working images
recovered from an earlier lab run, not rebuilt from source for this
deployment.

DPF itself runs OpenShift GitOps (ArgoCD) under the hood — in the
`openshift-gitops` namespace, **not** a namespace literally called
`argocd`. Before creating the ArgoCD `Application` that actually deploys
each service, DPF's own controller does a **native pre-check**: it fetches
the chart's `index.yaml` directly to validate the `DPUServiceTemplate`. That
pre-check is what fails on an untrusted/self-signed cert, and it happens
**before** ArgoCD ever gets involved — which is why getting a
properly-trusted cert for the chart source matters regardless of ArgoCD.

---

## Important: which NICo Core image this was validated against

`make deploy-site` doesn't currently pass `IMAGE_TAG`, so the Core chart
silently falls back to the placeholder `v0.0.1` tag — which, as of
2026-11-26, resolves to a `nico-core` build from **2026-10-22**
(`ghcr.io/rh-ecosystem-edge/dsx-ai-factory/infra-controller-core:v0.0.1`,
commit `5b5089df0`). This predates PR #2 (the main NICo+external-DPF
integration work, merged 2026-11-12) and PR #3. Everything in this guide
was validated against that Oct 22 binary — it proves the configuration and
chart-delivery approach works, **not** that PR #2/#3 or the combined
`openshift-dpf` automation PR specifically work, since that code wasn't
running. To actually exercise those, rebuild and push a `nico-core` image
from the intended branch/commit and set `global.image.repository`/tag
accordingly, or pass `IMAGE_TAG` explicitly to `deploy-site`.

## Prerequisites (must already be true before deploying)

- DPF Zero Trust platform installed (`dpf-operator-system` namespace
  exists, standalone `dpudeployment`/`flavor-zt` objects present from the
  platform install — these are DPF's own, pre-existing, and
  `nico-deployment-v2`/NICo's own flavor must never collide with them)
- `NICO_ENABLED=true` set on the openshift-dpf automation side
  (`NICO_DPU_DEPLOYMENT_NAME=nico-deployment-v2`, matching the deployment
  name NICo's own TOML config uses)
- DHCP relay configured on both CSL switches (`sn5600-csl-01`/`-02`) —
  `server-group` pointing at NICo's `nico-dhcp` MetalLB VIP (`172.16.3.251`
  in this environment). **Two separate pieces of config are required**, not
  one — see [DHCP relay](#dhcp-relay-two-pieces-of-config-not-one) below.
- MetalLB per-service VIPs for `nico-api`/`nico-dhcp`/`nico-dns`/`nico-pxe`
  reachable on the same subnet as the DPU p0 interfaces
  (`172.16.3.0/24` in this environment)
- The 4 GHCR packages under `ghcr.io/szigmon/nico-dpf-fixed-charts` are
  **public** (see [Manual step: GHCR visibility](#manual-step-ghcr-package-visibility))

---

## Deploy procedure

```bash
cd dsx-ai-factory-nico-next
./launchpad-e2e-deploy.sh
```

This runs, in order: prerequisites (`METALLB_MODE=dpf` — see
[the METALLB_MODE gotcha](#gotcha-metallb_mode-must-be-passed-to-both-targets)) →
site-infra → `vault-init` → NICo Core deploy with
`charts/values/generated/nico-core-launchpad.yaml` → health check → report
DPF/DPU object state.

It deliberately does **not** run the expected-machine registration step —
see [Manual step: expected-machine registration](#manual-step-expected-machine-registration-point-of-no-return).

### If `nico-core` is already deployed and just needs the values update

```bash
export PATH="$(pwd)/scripts/kustomize-post-renderer:$PATH"
helm upgrade nico-core components/infra-controller/helm -n nico-system \
  --reuse-values -f charts/values/generated/nico-core-launchpad.yaml \
  --post-renderer kustomize-post-renderer \
  --post-renderer-args "$(pwd)/kustomize/nico-core" \
  --wait --timeout 8m
```

**`--post-renderer-args` is required** — without it, this chart doesn't
deploy cleanly on this OpenShift cluster at all (see the SCC section below).

**Gotcha:** the post-renderer is `scripts/kustomize-post-renderer` in **this**
repo (a symlink to `render.sh`), added to `PATH` and invoked by bare name.
Don't confuse it with the similarly-named
`components/infra-controller/helm/kustomize-post-renderer` inside the
`infra-controller` submodule — that path doesn't exist there and passing it
directly to `--post-renderer` fails with `unable to find binary`. Always use
the `PATH`-based invocation above, not a hardcoded path into the submodule.

**Gotcha:** on the LaunchPad bastion, `kustomize` is installed via snap
(strict confinement, only the `home`/`network`/`removable-media` interfaces
connected). `render.sh` originally used `mktemp -d` (defaults to system
`/tmp`), which the confined `kustomize` binary can't see — snapd silently
substitutes an empty `/var/lib/snapd/void` for any path outside what its
interfaces grant, so `kustomize build` fails with `unable to find
kustomization.yaml` even though the real directory is populated correctly.
This only surfaces when `--post-renderer-args` is actually used (without
it, `render.sh` never calls `kustomize build` at all) — which nothing did
until the SCC-fix patches above. Fixed in `render.sh` by creating the temp
directory under `$HOME` instead (`mktemp -d
"$HOME/.kustomize-post-renderer.XXXXXX"`), which the `home` interface
covers.

`--reuse-values` is important — it preserves whatever `--set` flags an
earlier deploy used (e.g. certificate DNS names, image registry overrides)
that aren't captured in the values files themselves.

**Run this detached if going over SSH through a proxy** (Pomerium-style
bastion access can drop idle sessions mid-upgrade):

```bash
nohup helm upgrade ... > /tmp/nico-core-upgrade.log 2>&1 < /dev/null & disown
```

then poll `/tmp/nico-core-upgrade.log` from a fresh connection.

### Verify it worked

```bash
oc get dpuservicetemplate -n dpf-operator-system \
  -o custom-columns=NAME:.metadata.name,RECONCILED:'.status.conditions[?(@.type=="DPUServiceTemplateReconciled")].reason'

oc get applications.argoproj.io -n dpf-operator-system | grep carbide

oc get dpuservice -A | grep -E 'dhcp-server|dpu-agent|fmds|otelcol'
```

All 4 templates should show `Reconciled: Success`, 8 ArgoCD Applications
(2 per service — per-flavor variants) should show `Synced`/`Healthy`, and 8
`DPUService` objects should show `READY=True PHASE=Success`.

---

## Manual steps

### Manual step: GHCR package visibility

New GHCR packages default to **private**. DPF's chart-fetch mechanism has
no authentication option, so these must be public:

```bash
gh api --method PATCH "/user/packages/container/nico-dpf-fixed-charts%2Fnico-dpu-agent" -f visibility=public
gh api --method PATCH "/user/packages/container/nico-dpf-fixed-charts%2Fnico-dhcp-server" -f visibility=public
gh api --method PATCH "/user/packages/container/nico-dpf-fixed-charts%2Fnico-fmds" -f visibility=public
gh api --method PATCH "/user/packages/container/nico-dpf-fixed-charts%2Fnico-otelcol" -f visibility=public
```

If `gh api` returns 404 despite being logged in as the right account, it's
almost always a token-scope issue (`write:packages`/`delete:packages`
missing) — either `gh auth refresh -s write:packages,delete:packages`, or
use the web UI directly: each package's Settings page → Danger Zone →
Change visibility → Public → confirm by typing the package name.
Visibility changes can take a minute or two to propagate — if a check right
after changing it still shows `private`, wait and recheck before assuming
it failed.

### Manual step: nico-dhcp MAC allowlist

Restricts `nico-dhcp`'s Kea server to only answer known DPU p0 MACs — not
strictly required (dnsmasq doesn't conflict on this bastion, see above),
but recommended defense-in-depth before expected-machine registration.
`nico-dhcp-config`'s actual key is `kea_config.json` (not `kea-dhcp4.conf`,
despite some older docs referencing that name):

```bash
oc get configmap nico-dhcp-config -n nico-system -o json > /tmp/current-kea-config.json
python3 - <<'PYEOF'
import json
with open("/tmp/current-kea-config.json") as f:
    cm = json.load(f)
kea = json.loads(cm["data"]["kea_config.json"])
kea["Dhcp4"]["client-classes"] = [{
    "name": "known-dpus",
    "test": "substring(hexstring(pkt4.mac,':'),0,17) == 'e0:9d:73:87:03:70' or substring(hexstring(pkt4.mac,':'),0,17) == 'e0:9d:73:86:d4:52'",
    "only-if-required": False
}]
kea["Dhcp4"]["subnet4"][0]["pools"][0]["client-class"] = "known-dpus"
kea["Dhcp4"]["subnet4"][0]["reservations"] = [
    {"hw-address": "e0:9d:73:87:03:70", "ip-address": "172.16.3.240", "hostname": "tray-6-dpu"},
    {"hw-address": "e0:9d:73:86:d4:52", "ip-address": "172.16.3.241", "hostname": "tray-7-dpu"}
]
cm["data"]["kea_config.json"] = json.dumps(kea)
with open("/tmp/patched-kea-config.json", "w") as f:
    json.dump(cm, f)
PYEOF
oc apply -f /tmp/patched-kea-config.json
oc rollout restart deployment/nico-dhcp -n nico-system
oc rollout status deployment/nico-dhcp -n nico-system --timeout=90s
```

Applied and verified live on 2026-11-26 — `nico-dhcp` came back healthy
with the allowlist active.

**Update 2026-12-02: this does not survive `nico-api` restarts, and the
original MAC was wrong.** `nico-dhcp-config` is generated dynamically by
`nico-api` at runtime from its own site config, not by the Helm chart — so
there's no way to make this durable via `kustomize/nico-core/` (which only
patches Helm's rendered output at deploy time, before this ConfigMap even
exists) or via NICo's TOML config (no `client-class`/allowlist option
exists in `infra-controller`'s config schema). By the time this was
re-checked, the allowlist had reverted to completely absent (no filtering
at all, not just stale) — same non-durable-override pattern as the
`DPUFlavor` issue elsewhere in this doc. Separately, the original MAC for
tray-6 (`e0:9d:73:87:03:70`) didn't match the actual deployed DPU's MAC
(`e0:9d:73:87:03:85`) — re-patched with the correct MAC. **This needs to be
reapplied after every `nico-api` restart** until/unless NICo gains a
config-driven way to express this.

### Manual step: Vault BMC credential seeding (not yet done)

`secrets/machines/bmc/` only has a generic `site/root` entry as of
2026-11-26 — none of the 8 per-MAC credentials (4 DPU + 4 host, tray-6/7)
are seeded. This needs the real site BMC passwords and is deliberately left
for a human to do, not automated:

```bash
export VAULT_NS=nico-system
export VAULT_POD=vault-0
VAULT_TOKEN=$(oc get secret vault-unseal-secret -n $VAULT_NS -o jsonpath='{.data.root-token}' | base64 -d)

for MAC in "e0:9d:73:87:03:85" "E0:9D:73:87:03:85" \
           "e0:9d:73:86:d4:67" "E0:9D:73:86:D4:67"; do
  oc exec $VAULT_POD -n $VAULT_NS -- sh -c \
    "export VAULT_TOKEN=$VAULT_TOKEN VAULT_SKIP_VERIFY=true && \
     printf '{\"UsernamePassword\":{\"username\":\"root\",\"password\":\"<REAL_DPU_BMC_PASSWORD>\"}}' \
     | vault kv put secrets/machines/bmc/$MAC/root -"
done
# Repeat with the host BMC MACs/credentials (admin user, host BMC password).
```

Replace `<REAL_DPU_BMC_PASSWORD>` with the actual site credential — never
commit a real password into this file or any script.

### Manual step: expected-machine registration (point of no return)

Registering `compute-tray-6-dpu`/`compute-tray-7-dpu` and their host BMCs
via `POST /v2/org/ncx/nico/expected-machine` can trigger an **automatic
power-cycle of the real tray hardware**. Never run this as part of an
automated script. Confirm, before running it:

1. The 8 `DPUService` objects are `Ready`/`Success` (this deployment guide,
   above)
2. `nico-dhcp`'s Kea config has the MAC allowlist + `.240`/`.241`
   reservations for the two DPU p0 MACs
3. Vault has all 8 BMC MAC credentials seeded
   (`secrets/machines/bmc/<mac>/root`)

Exact payloads are in the site's network-config runbook (DPU + host BMC
registrations with real serials/MACs/IPs) — not duplicated here since they
contain site-specific hardware identifiers.

---

## DPU provisioning: `DPUAgentNotStarted` hang, flavor fix, and reprovision gotchas

### Symptom

A real DPU (tray-6, BlueField-3) got stuck in `PHASE: Error`,
`OSInstalled: False (DPUAgentNotStarted)` — DPF's own bootstrap `dpu-agent`
(NVIDIA's closed-source first-stage binary, baked into Ignition by
`dpf-hcp-provisioner-operator`; **not** NICo's own `forge-dpu-agent`) never
finishes starting, consistently timing out after ~20 minutes. Reproduced
twice independently (the original stuck DPU, and a fresh reprovision),
ruling out a one-off glitch.

### Root cause found: NICo's auto-generated DPUFlavor, not (only) an OS issue

Diffing the live NICo-generated flavor (`carbide-dpu-flavor-*`, auto-created
by `nico-api` at startup) against DPF's own proven `flavor-zt` (still
present on this cluster from the platform install) found concrete nvconfig
differences:

| nvconfig param | `flavor-zt` (proven) | NICo-generated (broken) |
|---|---|---|
| `NUM_OF_VFS` | 46 | 16 |
| `HIDE_PORT2_PF` | *(unset)* | `True` |
| `NUM_OF_PF` | *(unset)* | `1` |

`HIDE_PORT2_PF=True` + `NUM_OF_PF=1` hide the second port's PF at the
firmware level — but the **same** NICo-generated `DPUDeployment`'s own
`serviceChains` require `p1`/`pf1hpf` (port 2's host PF) to exist as a
service interface. NICo's generated flavor directly contradicts its own
generated service chain. This also independently confirms an older,
already-known issue: NICo's auto-generated flavor hardcodes Ubuntu/Debian
assumptions regardless of target OS — `hbn_apparmor_config_files()` in
`infra-controller`'s `crates/dpf/src/flavor.rs` unconditionally writes
`/etc/apparmor.d/*` and `/etc/default/lldpd` for **every** deployment type
(there's a test literally named
`every_deployment_type_includes_hbn_apparmor_extensions`) — meaningless on
RHCOS (SELinux, not AppArmor), though those specific files are inert rather
than the actual cause of the hang.

**Fix applied:** created `carbide-dpu-flavor-rhcos-fix-20261201` — identical
to the NICo-generated flavor except nvconfig matches `flavor-zt` exactly
(`HIDE_PORT2_PF`/`NUM_OF_PF` dropped, `NUM_OF_VFS=46` restored), keeping
`PF_TOTAL_SF=30` (NICo needs 27+ SFs) and NICo's own HBN/OVN-encap
`configFiles`/`ovs` script (legitimately needed, unlike the apparmor/lldpd
ones). Pointed `nico-deployment-v2` at it:
```bash
oc patch dpudeployment nico-deployment-v2 -n dpf-operator-system --type merge \
  -p '{"spec":{"dpus":{"flavor":"carbide-dpu-flavor-rhcos-fix-20261201"}}}'
```
**Not yet confirmed working end-to-end** — reprovision against this flavor
was in progress when this doc was last updated; see the durable-fix note
below once proven. This override is a live cluster object, not (yet) part
of any committed manifest — `nico-api` restarting will NOT revert it (unlike
the old lab's live-flavor-override pattern), since `nico-deployment-v2.spec`
isn't NICo-generated config, it's a Kubernetes object NICo's controller only
touches via the flavor name reference. The **durable** fix still belongs in
`infra-controller`'s `crates/dpf/src/flavor.rs` (make `HIDE_PORT2_PF`/
`NUM_OF_PF`/`NUM_OF_VFS` consistent with however many ports a given
deployment's `serviceChains` actually use) — worth a PR once this is
confirmed to actually fix the hang, similar in spirit to PR #3.

### Reprovision gotcha: deleting `DPUDevice`/`DPU` CRs directly orphans the `DPUNode` reference

The supported way to reprovision a DPU is `nico-admin-cli dpu reprovision`
(updates NICo's internal database and the Kubernetes CRs together). Without
working admin-cli access (see the `nico-admin-cli` auth gap above), we
forced a reprovision by deleting the `DPU`/`DPUDevice` CRs directly via
`oc delete`. This causes a real, reproducible inconsistency:

- NICo's internal PostgreSQL database (the actual source of truth — no
  Kubernetes CRD tracks this) is never told the device went away, so it
  never updates its own records.
- DPF/NICo's BMC-based hardware rediscovery still sees the physical DPU
  answering Redfish and creates a **new** `DPUDevice` CR keyed by serial
  number (e.g. `mt2501602kvr`) instead of the old MAC-based name
  (`device-<mac>`).
- The pre-existing `DPUNode` object (deliberately *not* deleted, to keep the
  physical-slot identity) still has `spec.dpus: [{name: <old-device-name>}]`
  pointing at the now-gone CR. The new `DPUDevice` sits stuck at
  `NodeAttached: False ("No DPUNode found")` indefinitely — it does **not**
  self-heal.

**Fix:** patch the stale reference:
```bash
oc patch dpunode <node-name> -n dpf-operator-system --type merge \
  -p '{"spec":{"dpus":[{"name":"<new-device-name>"}]}}'
```
Then a new `DPU` object gets created automatically. **Prefer fixing
`nico-admin-cli` access first** so this manual CR surgery isn't needed for
future reprovisions.

## Workarounds and fixes applied (and why)

### The original failure

`nico-api` was `CrashLoopBackOff` for 22+ hours:
```
DPUServiceTemplate.svc.dpu.nvidia.com "carbide-dhcp-server" is invalid:
spec.helmChart.source.version: Invalid value: "": should be at least 1 chars long
```
Root cause: `[dpf] enabled = true` was set, but none of the 4
`[dpf.services.*]` blocks had explicit `helm_version`/image overrides. The
Rust default (`COMPILE_TIME_HELM_VERSION`, baked in by NVIDIA's internal
CI) is empty when the image is built outside that pipeline.

**Fix:** explicit `helm_repo_url`/`helm_chart`/`helm_version`/
`docker_repo_url`/`docker_image_tag` for all 4 services in
`nico-core-launchpad.yaml`. This alone fixed the crash loop.

### Gotcha: `METALLB_MODE` must be passed to both targets

`make deploy-prereqs` and `make deploy-all-site` are separate `make`
invocations. `METALLB_MODE` defaults to `standalone` — if it's only passed
to `deploy-all-site`, `deploy-prereqs` installs a redundant MetalLB that
conflicts with DPF's. Pass `METALLB_MODE=dpf` to **both**.

### Why GHCR, not quay or a self-hosted repo

Three approaches were tried, in this order:

1. **Self-hosted in-cluster chart repo** (plain nginx + ConfigMap, recreating
   a pattern that worked on an earlier lab cluster). Charts recovered from
   an Nov 8 cluster backup, repo deployed, confirmed serving correctly —
   but DPF's native pre-check rejected the fresh self-signed TLS cert
   (`x509: certificate signed by unknown authority`). NVIDIA documents an
   official fix for this
   (`DPFOperatorConfig.spec.provisioningController.customCASecretName`),
   and it worked when tested — but it's a change to DPF's own operator
   config, which this project deliberately avoids (DPF's config is tested
   as-is by the DPF Red Hat team; the whole point of the NICo integration
   is to change what NICo owns, not what DPF owns).
2. **quay.io** (`quay.io/szigmon/nico`, already used for images). Pushing a
   *new* chart as its own repo path failed with a clean 401 — the
   available credentials can write to the existing `nico` repo but can't
   auto-create new ones. Fixable (pre-create repos via the quay web UI, or
   grant the robot account org-level "create repository" rights) but not
   done.
3. **GHCR** (`ghcr.io/<user>/<new-path>`) — auto-creates a package on first
   push under a personal namespace, no pre-creation step. Confirmed working
   immediately. Real CA-trusted cert, so DPF's pre-check passes with zero
   DPF-side configuration. This is what's actually deployed.

If quay's permissions are ever fixed, the charts could move there with no
functional difference — GHCR won on registry *permissions*, not on any
property of the chart content itself.

### `nico-dpu-agent` chart fix — ported upstream, not just worked around

The Nov 8 lab-proven `nico-dpu-agent` chart (`0.1.11`) has a feature
(`xplaneMaintenance`, Spectrum-X maintenance socket access) that was never
merged back into the committed chart source in
`rh-ecosystem-edge/infra-controller` (`bluefield/charts/nico-dpu-agent`,
still at `0.1.5` there). The committed chart had the container-level
`volumeMounts` for this feature already wired in `daemonset.yaml`, but the
pod-level `hostPath` volumes backing them were missing entirely, and
`values.yaml`/`values.schema.json` had no default/schema for it — meaning
enabling the feature as committed would render a broken DaemonSet. Fixed
in <https://github.com/rh-ecosystem-edge/infra-controller/pull/3> (open,
unmerged as of this writing). This PR doesn't affect what's actually
deployed on LaunchPad — the deploy uses the already-verified lab-proven
chart (now published on GHCR) directly, independent of whether PR #3
merges.

**Not touched, deliberately:** `nico-dhcp-server` and `nico-fmds`'s
committed chart source is already *ahead* of what was lab-tested (newer
VPC-NAD templates, untested here). `nico-otelcol`'s committed chart has an
entire `puntStatsHelper` sidecar feature the lab build never had. Porting
either "forward" would introduce untested behavior — left alone.

### dnsmasq: verified, not needed

The network-config runbook describes a DPU-MAC ignore-rule requirement for
dnsmasq (to prevent it answering DHCP for DPU p0 interfaces instead of
NICo's own DHCP). On this bastion, verified unnecessary: dnsmasq's
`dhcp-range`s only cover `172.16.0.x`/`172.16.2.x`, it's bound to
`bind-interfaces` + explicit `listen-address` (`127.0.0.1`, `172.17.0.1`,
`172.16.0.1` — nothing on `172.16.3.0/24`), and the DHCP relay unicasts
directly to NICo's VIP (`172.16.3.251`), which dnsmasq never listens on.
There's no path for dnsmasq to ever see or answer a DPU DHCP request here.
Re-verify if dnsmasq's config changes.

### DHCP relay: two pieces of config, not one

Configuring `nv set service dhcp-relay INBAND server-group ...
upstream-interface ... downstream-interface ...` is not sufficient on its
own. A separate toggle is also required:

```bash
nv set service dhcp-relay INBAND agent state enabled
nv config apply
```

Without it, the relay config exists but doesn't actually relay anything.
Check `nv show service dhcp-relay INBAND` for both the `server-group`/
interface config **and** the `agent > state` field.

### SSH/Pomerium session drops kill unguarded remote processes

Long-running remote commands (helm upgrades with multi-minute `--wait`
timeouts) can be killed mid-flight if the SSH session drops (observed with
this bastion's Pomerium-based access). Always run long commands detached:

```bash
nohup <command> > /tmp/output.log 2>&1 < /dev/null & disown
```

then poll the log file from a fresh connection — never rely on a single
SSH session staying open for more than a couple of minutes.

### `helm upgrade --reuse-values` resets manually-scaled-to-zero components

`nico-hardware-health` and `nico-ssh-console-rs` were deliberately scaled to
0 replicas on this cluster (confirmed via ReplicaSet history: both at
`DESIRED: 0` since 2026-11-29). `--reuse-values` only preserves values
actually tracked in the Helm release (the values file + any `--set`
overrides) — it does **not** know about an out-of-band `oc scale` done
outside Helm. A later `helm upgrade --reuse-values` (even one only touching
an unrelated value, like `nico-api.auth.additionalIssuerCns`) re-renders
every chart's `spec.replicas` from its default, silently resetting both
back to `1`.

On 2026-12-01 this happened and created new ReplicaSets at `DESIRED: 1` for
both. No pod actually started only because OpenShift's SCC admission
rejected them outright (`SYS_PTRACE`/`IPC_LOCK` capabilities not permitted
by any bound SCC, plus `fsGroup`/`runAsUser` values outside the allowed
range) — the *same* upgrade attempt also failed for this reason (see
below), which is what prevented the reset from silently taking effect. Do
not rely on this: it's a side effect of an unrelated failure, not a safety
mechanism.

**Fix (2026-12-02):** `nico-hardware-health.replicas: 0` and
`nico-ssh-console-rs.replicas: 0` are now pinned directly in
`kustomize/nico-core/patches/fix-hardware-health-security-context.yaml` and
`fix-ssh-console-security-context.yaml` (see the SCC section below — these
patches were needed anyway) — this survives any future
`--reuse-values` upgrade as long as `--post-renderer-args` is always passed.

### SCC admission rejects `nico-api`/`nico-dns`/`nico-pxe`/`nico-hardware-health`/`nico-ssh-console-rs`/`nico-dsx-exchange-consumer` pods

The 2026-12-01 upgrade attempt failed (`UPGRADE FAILED: context deadline
exceeded`) because new ReplicaSets for these components couldn't create
pods at all:
```
unable to validate against any security context constraint: [...
provider restricted-v3: .containers[0].capabilities.add: Invalid value:
"SYS_PTRACE": capability may not be added, ...]
```

**Root cause:** the live (then-deployed) revision 12 `nico-api` pod was
confirmed still requesting `SYS_PTRACE` and running fine — admitted under
`restricted-v2`, which does **not** allow that capability. SCC admission is
only enforced at pod-creation time, not continuously, so that pod kept
running on a stale grant while any *new* pod creation attempt now gets
rejected under the cluster's current (correctly stricter) SCC rules. This
isn't something our upgrade broke — it's a pre-existing gap in this repo's
deploy process that a coincidentally-failing upgrade surfaced.

**Fix:** this exact problem (SYS_PTRACE/IPC_LOCK not permitted by OpenShift's
restricted SCC) was already solved, with working kustomize patches, in the
sibling `ncp-dsx-nico-deploy` repo
(`helm/kustomize/nico-core/patches/fix-*-security-context.yaml`) — this
repo's own `scripts/kustomize-post-renderer` supports an optional
`--post-renderer-args <dir>` for exactly this, but nothing was ever passed
for LaunchPad, and no `kustomize/` directory existed here at all. Ported the
needed subset (core, dns, pxe, hardware-health, ssh-console,
dsx-exchange-consumer — **not** dhcp, which creates pods fine here as-is)
into `kustomize/nico-core/`, verified locally with `helm template` +
`--post-renderer-args` that `SYS_PTRACE`/`IPC_LOCK` are gone from every
affected component. **Always pass `--post-renderer-args
"$(pwd)/kustomize/nico-core"`** on this repo's `helm upgrade`/`helm install`
for `nico-core` from now on — see the updated command above.

### Helm release stuck in `pending-upgrade` after a killed process

If an upgrade gets killed mid-flight (session drop, manual interrupt), the
Helm release can get stuck in `pending-upgrade`, blocking any further
`helm upgrade` with `another operation ... is in progress`. Fix:

```bash
helm rollback nico-core <last-known-good-revision> -n nico-system
```

`helm history nico-core -n nico-system` shows which revision was last
actually `deployed`. A release in plain `failed` status (not
`pending-upgrade`) does **not** need this — `helm upgrade` can proceed
directly from `failed`.
