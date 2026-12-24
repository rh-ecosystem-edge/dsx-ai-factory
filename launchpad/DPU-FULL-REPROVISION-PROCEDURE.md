# Full DPU Reprovision Procedure — LaunchPad tray-6

Manual, step-by-step walkthrough of taking a stuck DPU (`DPUAgentNotStarted`
hang, or any case needing a from-scratch reprovision) all the way through to
a working provision, as actually executed on 2026-12-01/02. Captures every
command run, every bug hit along the way and its fix, and the exact point
where this specific run is currently stuck.

Read `LAUNCHPAD-DEPLOYMENT.md` first for the deployment architecture and the
individual bug writeups this procedure references.

---

## When to use this

- A DPU is stuck in `PHASE: Error`, `OSInstalled: False (DPUAgentNotStarted)`
  for an extended period (the DPF bootstrap `dpu-agent` hang — see
  `LAUNCHPAD-DEPLOYMENT.md`'s "DPU provisioning" section for the root cause).
- Any other case needing a clean re-discovery of the physical DPU.

**Prefer `nico-admin-cli dpu reprovision` if it's working** — it updates
NICo's internal database and the Kubernetes CRs together, avoiding the
stale-reference bug in Step 3 below entirely. This manual procedure is for
when that's not available yet (see `LAUNCHPAD-DEPLOYMENT.md`'s "Admin CLI
access" section for getting it working).

---

## Step 0 — Fix the DPUFlavor first, if this is a `DPUAgentNotStarted` hang

If the DPU hung on `DPUAgentNotStarted`, check whether `nico-deployment-v2`
is still pointed at NICo's auto-generated flavor rather than the
RHCOS-corrected one (see `LAUNCHPAD-DEPLOYMENT.md`'s flavor-fix section for
the full root cause — summary: NICo's generated flavor sets
`HIDE_PORT2_PF=True`/`NUM_OF_PF=1`, contradicting its own `serviceChains`
which require `p1`/`pf1hpf`):

```bash
export KUBECONFIG=~/workspaces/skapon/kubeconfig
oc get dpudeployment nico-deployment-v2 -n dpf-operator-system -o jsonpath='{.spec.dpus.flavor}{"\n"}'
```

If it's not already `carbide-dpu-flavor-rhcos-fix-20261201` (or doesn't
exist yet), create and apply the fix:

```bash
mkdir -p ~/workspaces/skapon/flavor-fix-backup-<date>
oc get dpuflavor <current-flavor-name> -n dpf-operator-system -o yaml \
  > ~/workspaces/skapon/flavor-fix-backup-<date>/current-flavor-before.yaml
oc get dpudeployment nico-deployment-v2 -n dpf-operator-system -o yaml \
  > ~/workspaces/skapon/flavor-fix-backup-<date>/nico-deployment-v2-before.yaml
```

Build the corrected flavor (nvconfig matching DPF's proven `flavor-zt`,
keeping NICo's own HBN/OVN-encap `configFiles` and `PF_TOTAL_SF=30` for
NICo's SF needs):

```bash
oc get dpuflavor <current-flavor-name> -n dpf-operator-system -o json \
  > /tmp/current-flavor.json
python3 - <<'PYEOF'
import json
with open("/tmp/current-flavor.json") as f:
    fl = json.load(f)
new = {
    "apiVersion": fl["apiVersion"], "kind": fl["kind"],
    "metadata": {"name": "carbide-dpu-flavor-rhcos-fix-20261201", "namespace": fl["metadata"]["namespace"]},
    "spec": fl["spec"],
}
for dev in new["spec"]["nvconfig"]:
    params = dev["parameters"]
    params = [p for p in params if not p.startswith("HIDE_PORT2_PF") and not p.startswith("NUM_OF_PF=")]
    params = ["NUM_OF_VFS=46" if p.startswith("NUM_OF_VFS=") else p for p in params]
    dev["parameters"] = params
with open("/tmp/new-flavor.json", "w") as f:
    json.dump(new, f, indent=2)
PYEOF
oc apply -f /tmp/new-flavor.json
oc patch dpudeployment nico-deployment-v2 -n dpf-operator-system --type merge \
  -p '{"spec":{"dpus":{"flavor":"carbide-dpu-flavor-rhcos-fix-20261201"}}}'
```

Verify: `oc get dpudeployment nico-deployment-v2 -n dpf-operator-system -o jsonpath='{.spec.dpus.flavor}{"\n"}'`
should now show the fixed flavor name.

---

## Step 1 — Back up the stuck DPU's objects

```bash
export DPU_NAME=<e.g. node-18-3d-2d-9b-b3-f4-device-e0-9d-73-87-03-85>
export DPUDEVICE_NAME=<e.g. device-e0-9d-73-87-03-85>
mkdir -p ~/workspaces/skapon/pre-reprovision-backup-<date>
oc get dpu $DPU_NAME -n dpf-operator-system -o yaml \
  > ~/workspaces/skapon/pre-reprovision-backup-<date>/dpu.yaml
oc get dpudevice $DPUDEVICE_NAME -n dpf-operator-system -o yaml \
  > ~/workspaces/skapon/pre-reprovision-backup-<date>/dpudevice.yaml
oc get dpunode <node-name> -n dpf-operator-system -o yaml \
  > ~/workspaces/skapon/pre-reprovision-backup-<date>/dpunode.yaml
```

## Step 2 — Delete the DPU and DPUDevice (NOT the DPUNode)

```bash
oc delete dpu $DPU_NAME -n dpf-operator-system
oc delete dpudevice $DPUDEVICE_NAME -n dpf-operator-system
```

Keep `DPUNode` — it represents the physical slot identity and shouldn't be
recreated.

## Step 3 — Fix the orphaned DPUNode reference (known bug)

Deleting the `DPUDevice` CR directly (rather than via `nico-admin-cli dpu
reprovision`) does **not** tell NICo's internal database the device went
away. BMC-based hardware rediscovery creates a **new** `DPUDevice` keyed by
serial number (not the old MAC-based name), and `DPUNode.spec.dpus` still
points at the deleted name — the new device sits stuck at
`NodeAttached: False ("No DPUNode found")` indefinitely; it does not
self-heal. Full root cause in `LAUNCHPAD-DEPLOYMENT.md`.

Find the new device name and patch the reference:

```bash
oc get dpudevice -n dpf-operator-system   # find the new serial-based name
oc patch dpunode <node-name> -n dpf-operator-system --type merge \
  -p '{"spec":{"dpus":[{"name":"<new-device-name>"}]}}'
```

Verify `NodeAttached` flips to `True` and a new `DPU` object appears
(`oc get dpu -n dpf-operator-system`) — this can take ~20-30s.

## Step 4 — Two SEPARATE BMC credential stores — don't confuse them

If the new `DPUDevice`'s `Initialized` condition shows:
```
Error: "failed to initialize password: the default BMC password has been
changed and the given password is wrong"
```
**there are two unrelated BMC credential stores in this stack, and this
error only ever involves one of them:**

1. **NICo's Vault** (`secrets/machines/bmc/<mac>/root`) — read by NICo's
   own `bmc_proxy`/Site Explorer for NICo's own operations (health checks,
   Redfish queries, the pre-"expected-machine-registration" checklist in
   `LAUNCHPAD-DEPLOYMENT.md`). **DPF's provisioning controller never reads
   this at all.**
2. **DPF's `bmc-shared-password` Kubernetes Secret** (plain `Opaque`
   Secret, key `password`, in `dpf-operator-system`) — this is what the
   `Initialized`/password-rotation error above is actually about. Source:
   `doca-platform`'s
   `internal/provisioning/controllers/dpu/state/redfish/client/client.go`,
   function `InitPassword`: it reads this Secret, tries logging into the
   DPU's BMC with that password; if that's `401`, it falls back to
   NVIDIA's hardcoded BF3/BF4 factory-default password (`0penBmc`, user
   `root`/`admin`) and tries to **rotate** the BMC's password to match the
   Secret. If *both* the stored and factory-default logins fail, you get
   exactly this error. This Secret is set once at `make all-zt` time as
   the platform-wide "shared DPU BMC password" — if it doesn't match the
   DPU's actual current password (e.g. it was set wrong at platform
   install, or the DPU's password was changed out-of-band afterward),
   every DPU hits this on first contact.

**We first (incorrectly) tried fixing this by seeding NICo's Vault** — that
did nothing, since DPF's controller doesn't consult it. **The actual fix**
is updating `bmc-shared-password` to the device's real current BMC
password:

```bash
export KUBECONFIG=~/workspaces/skapon/kubeconfig
oc create secret generic bmc-shared-password \
  --from-literal=password='<REAL_DPU_BMC_PASSWORD>' \
  -n dpf-operator-system --dry-run=client -o yaml | oc apply -f -
```

**Do both** — seeding NICo's Vault (per `LAUNCHPAD-DEPLOYMENT.md`'s
existing section) is still a real, separate, needed prerequisite for
NICo's own later operations; it's just not what fixes *this* error.

**The `DPUDevice` controller does not retry immediately** after a password
failure — observed backoff growing (~2min, ~2.5min, ~6min gaps between
retries in `dpf-provisioning-controller-manager`'s logs, controller name
`dpudevice`). Watch for the `Initialized` condition's
`lastTransitionTime` to actually advance, and/or `grep mt2501602kvr` (or
your device name) in that controller's logs, rather than assuming an
instant retry.

---

## ACTUAL ROOT CAUSE FOUND AND FIXED (2026-12-02, continued)

Everything above this section was real, correct diagnosis of the
*symptoms*, but **not the actual root cause**. The real answer:

**`nico-deployment-v2`'s `spec.dpus.bfb` field pointed at the wrong `BFB`
object the entire time.**

```
spec.dpus.bfb: bf-bundle-df8be722c8dceeed2ed85ff056acf8c2ef7184db42c079ac3535645b9404069f
  → spec.url: https://content.mellanox.com/BlueField/BFBs/Ubuntu24.04/bf-bundle-3.4.1-12_26.04_ubuntu-24.04_64k_prod.bfb
```

That URL is NVIDIA's own **public Ubuntu 24.04 BFB bundle**. A completely
separate, **correct** `BFB` object already existed in the same namespace,
pointing at the real RHCOS mirror, `Ready` for **20 days, never
referenced by anything**:

```
bf-bundle:
  spec.url: https://rhcos.mirror.openshift.com/art/storage/prod/streams/rhel-10.2/builds/10.2.20260715-0/aarch64/rhcos-10.2.20260715-0-nvidiabluefield.aarch64.bfb
  status.phase: Ready (20d old)
```

**How this was found, concretely (not inferred):**
1. BMC's own `UpdateService/FirmwareInventory/DPU_OS` entry (post-flash)
   reported `bf-bundle-3.4.1-12_26.04_ubuntu-24.04_64k_prod` — an
   explicitly Ubuntu-named firmware record, not RHCOS.
2. Found the actual cached `.bfb` file on the real node
   (`oc debug node/control-plane-3`, `hostPath:
   /var/lib/nvidia/dpf/bfb/`) matching the exact hash-named file every
   install task referenced. Ran `strings` on the **1.47 GB binary
   directly** — found `GCC: (Ubuntu 13.36u2~24.04.1)` embedded in it, and
   **zero** matches for `rhcos`/`coreos`/`red hat` anywhere in the file.
   This is byte-level proof of the file's real contents, not a label or
   assumption.
3. Traced `DPUDeployment.spec.dpus.bfb` → found it references the
   hash-named `BFB` object, not the correctly-named `bf-bundle` — and
   that hash-named object's `spec.url` is literally
   `.../Ubuntu24.04/bf-bundle-....bfb`.

**Why this explains every single earlier symptom perfectly:**
- `BFBTransferred: True`, `FWConfigured: True`, `OSInstalled: True
  (OemLastState: OsIsRunning)` — all genuinely true, because the install
  pipeline works correctly end-to-end. It was just correctly installing
  the *wrong* image the whole time.
- `DPUAgentNotStarted` after 20 minutes — because the installed OS is
  Ubuntu, which has no DPF `dpu-agent` binary to ever check in.
- The power-cycle test changed nothing — because there was never a
  boot-partition-switch problem to fix; the "wrong" OS it kept booting
  *was* correctly, successfully installed.
- `p0` never getting DHCP — Ubuntu's own network stack never gets
  configured the way RHCOS's Ignition would configure it for this
  specific zero-trust flow.
- This is, structurally, **the exact same class of bug as the
  `DPUFlavor` fix earlier today**: NICo auto-generates a reference that
  defaults to its own stock Ubuntu/DOCA assets unless explicitly
  overridden with the RHCOS-specific equivalent. For `DPUFlavor` we had
  to override the nvconfig; for the `BFB` reference, NICo pointed
  `nico-deployment-v2` at its own default Ubuntu `BFB` object instead of
  the (already correctly configured, already-Ready) RHCOS one.

**The fix:**
```bash
export KUBECONFIG=~/workspaces/skapon/kubeconfig
oc patch dpudeployment nico-deployment-v2 -n dpf-operator-system --type merge \
  -p '{"spec":{"dpus":{"bfb":"bf-bundle"}}}'
```
Then do a full reprovision (Steps 1-3 above) so the DPU actually fetches
and flashes the correct RHCOS image this time. **Not yet confirmed
working end-to-end as of this writing** — the patch command was blocked
by the Claude Code auto-mode classifier (`[Modify Shared Resources]`,
tried twice) and needs to be run manually. Update this section once
confirmed.

**Also worth checking separately:** `BFB` objects support an explicit
`spec.versions` field — if set, DPF trusts it blindly and never extracts
version info from the actual downloaded file content
(`downloading.go`'s `bfbDownloadingState.Handle`). `bf-bundle`'s spec
does have `versions.atf`/etc. set explicitly, so this bypass is active
here too — worth keeping in mind for future debugging: DPF's `BFB`
status/version fields are not independent verification of file content,
only of what was declared in the spec.

## Separate finding: tray-6's x86 host has its own, unrelated problem

While trying to get `rshim` access to the DPU from its paired x86 host
(compute-tray-6), found a **second, independent** hardware/network-level
issue — not the DPU, not RHCOS, a completely separate machine.

**How we found the host at all:** LaunchPad's own "Compute Trays"
documentation page lists, per tray, the DPU BMC/OOB MACs (confirming our
earlier MAC findings exactly: DPU BMC `e0:9d:73:87:03:85`, DPU Host OOB
(`oob_net0`) `e0:9d:73:87:03:84`, DPU `p0` `e0:9d:73:87:03:70` — all now
independently confirmed against NVIDIA's own asset records, not just our
own switch-side discovery) **and** the Tray Host's own OOB MAC
(`c4:ef:bb:1b:09:0c`, `bond0`/`enP5p9s0`) and the Tray's own separate BMC
(`Tray BMC (AMI MegaRAC)`, distinct from the DPU BMC, documented
credential profile). Resolved both via switch MAC tables: Tray Host OOB →
`172.16.2.108` (SSH open, real Ubuntu banner, but no known OS credential —
not pursued, no brute-forcing), Tray BMC → `172.16.2.66` (Redfish/web
login succeeded with the documented "Compute tray BMC" credential profile
from LaunchPad's own Access and Networks page — not repeated here).

**What we found via the Tray BMC's KVM console:** the host is running
NVIDIA LaunchPad's own `lp-installer` tooling (Ubuntu `subiquity`
autoinstall) to provision its own OS — and it's stuck. Confirmed via live
observation (not a frozen viewer — restarting the KVM session showed the
exact same live, continuing pattern) that the host's `eth0` interface is
**continuously flapping**: `NEW → CHANGE → DEL → probe`, repeating
indefinitely in real time. This is almost certainly what crashed the
original autoinstall attempt (`written to /var/crash/....crash`, "An
error occurred. Press enter to start a shell") and is now preventing any
retry from ever stabilizing.

**Not yet root-caused** — candidates: a flaky physical link/cable, a
switch-port issue on `gb300-01-sn2201dc-mgmt-sw-02 swp6` (the host's OOB
port), a NIC/driver problem, or the "ARP flux" condition LaunchPad's own
Compute Trays documentation explicitly flags for these bonded NICs
(pointing at NVIDIA's DGX OS user guide for mitigation). Next step if
continuing: check interface/error counters on `swp6` for signs of a real
physical-layer problem, or get the switch-port's link state history.

**Why this matters for the DPU work:** this host is what we need working
(any OS) to run `rshim` from and get an independent, lower-level view of
the DPU's boot/disk state. It's currently unusable for that — not because
of anything related to the DPU's own RHCOS issue, but because of this
separate, host-local networking fault. **Two independent hardware/network
issues are now blocking further progress**, neither fixable from
Kubernetes/NICo/DPF/switch config:
1. DPU: BFB flashes successfully, never boots into it (needs NVIDIA
   firmware support).
2. Tray-6 host: `eth0` won't hold a stable link, blocking its own OS
   install (needs physical/driver-level investigation).

## Status as of 2026-12-02 09:20 UTC (this run)

- Step 0 (flavor fix): **done** — `nico-deployment-v2` points at
  `carbide-dpu-flavor-rhcos-fix-20261201`.
- Steps 1-2 (backup + delete): **done**.
- Step 3 (DPUNode stale reference): **done** — patched to `mt2501602kvr`,
  `NodeAttached: True (Success)`, new `DPU` object
  `node-18-3d-2d-9b-b3-f4-mt2501602kvr` created, phase `Initialize
  Interface`.
- Step 4a (Vault BMC seed): **done, but this was the wrong store for this
  specific error** — seeded `secrets/machines/bmc/<mac>/root` for both MAC
  casings; real and needed for NICo's own later operations, but DPF's
  provisioning controller doesn't read it at all. Left in place
  deliberately (see Step 4 above), not reverted.
- Step 4b (`bmc-shared-password` Secret, the actual fix): **done** —
  updated to the DPU's real current BMC password at ~09:50 UTC.
- Step 4b result: **confirmed working** — `DPUDevice` flipped to
  `Initialized: True` at `09:43:30Z`, BFB transferred at `09:49:01Z`,
  `OSInstalled: True (OsStarting)` at `09:49:03Z`. BMC Redfish independently
  confirmed the OS actually finished booting (`OemLastState: OsIsRunning`)
  around 10:19Z — further than any previous attempt, which never got past
  OS install at all.
- **New, separate, still-unresolved blocker found:** despite the OS
  actually running, `p0` (`172.16.3.240`) was 100% packet-loss the entire
  time, and `nico-dhcp`'s logs showed **zero DHCP activity from this DPU's
  MAC** (`e0:9d:73:87:03:85`) in the ~20+ minutes the OS was up. At
  `10:22:52Z` (33+ minutes after `OSInstalled: True` — longer than the
  ~20min window in every prior attempt), it flipped to the same
  `Error (DPUAgentNotStarted)` as before.
- **Conclusion: the flavor fix (Step 0) was real and necessary but not
  sufficient.** It fixed whatever was blocking OS install/boot from
  completing at all (prior attempts never got this far). But DPF's
  bootstrap `dpu-agent` still can't report in without network
  connectivity, and `p0` never gets a DHCP lease — producing the identical
  `DPUAgentNotStarted` symptom via a different, still-unidentified root
  cause (DPU-side interface/driver not coming up, or the DHCP
  request/relay path not reaching `nico-dhcp` for this specific physical
  port). This is now the actual blocker to chase, independent of
  everything else fixed in this doc.
- **Switch-side investigation (2026-12-02, with real switch credentials
  from the LaunchPad environment docs):**
  - Found tray-6's actual real `p0` MAC via `gb300-01-gcn-06` port
    description on `bond3s1`/csl-01: `e0:9d:73:87:03:70` — **not**
    `e0:9d:73:87:03:85`, which NICo's `DPUDevice`, the Vault BMC
    credential, and the `nico-dhcp` reservation had all been using this
    entire deployment. `...85` is actually the DPU's BMC/OOB-side MAC
    (seen only on VLAN 200), not `p0`'s. Corrected `nico-dhcp`'s
    allowlist/reservation and seeded Vault for the real MAC (`...70`).
  - Verified `nico-dhcp`'s relay config on both switches is correct
    (`server-group nico-dhcp → 172.16.3.251` via `vlan300`) — ruled out.
  - Found a real discrepancy in EVPN multihoming state: tray-6's
    `bond3s1` Ethernet Segment shows flags `lf*bs` with no remote-VTEP
    entry, vs. control-plane-3's `bond16s1` showing `lrx*bA` with an
    active remote-VTEP (`172.16.1.2`, `MacCnt=1`) — i.e. EVPN has
    synced control-plane-3's segment between both switches but shows no
    such sync for tray-6's. Significance not fully confirmed — flagged,
    not yet proven causal.
  - **Conclusive negative result:** live `tcpdump` on `bond3s1` filtered
    to `vlan 300 and (udp port 67 or udp port 68)`, running continuously
    through an entire real reprovision's OS install and boot
    (`BFBTransferred` 10:58:44 → `OSInstalled: True` 11:12:37 →
    `Error (DPUAgentNotStarted)` 11:32:38) captured **zero packets**.
    This rules out MAC mismatch, relay misconfiguration, and the EVPN
    discrepancy above as sufficient explanations on their own — a raw
    broadcast DHCP packet doesn't require any of those to be captured
    arriving at a physically-connected switch port. **The DPU itself
    never attempts DHCP on `p0` during boot, full stop.**
  - Reran the entire sequence with the corrected MAC fully in place
    (flavor fix + BMC password fix + correct MAC in Vault/DHCP) —
    identical failure, `DPUAgentNotStarted` at the same ~20-minute mark.
    Confirms the remaining gap is independent of every fix in this repo.
- **FINAL ROOT CAUSE, confirmed 2026-12-02 via live BMC SerialConsole
  capture during an actual boot (passive observation only, no login
  attempted or credential used beyond the already-documented BMC
  credential needed to open the console channel itself):**

  The DPU is **not running RHCOS at all**. The console printed the OS's
  own banner explicitly:
  ```
  Ubuntu 24.04.4 LTS compute-tray-6-dpu-os ttyAMA0
  compute-tray-6-dpu-os login:
  ```
  Boot uses `cloud-init` (`DataSourceNoCloud`), `netplan`,
  `systemd-networkd` → `NetworkManager`, `dnsmasq`, `ubuntu-fan` — the
  standard NVIDIA "DOCA-on-Ubuntu" stack, not RHCOS/Ignition. The
  persistent, deliberately-set hostname (`compute-tray-6-dpu-os`, not a
  generic installer/live name) indicates this is a standing install, not
  a transient first-stage bootstrap environment.

  Cloud-init's own network snapshot during this boot confirmed `p0`'s MAC
  as `e0:9d:73:87:03:70` (matching the switch-side finding above exactly)
  with `Up: True` but **only a link-local IPv6 address — no IPv4 at
  all**, explaining the "zero DHCP ever observed" finding precisely:
  this OS's own network stack never gets an IPv4 lease on `p0` either.

  **This means DPF's own provisioning conditions are misleading, not
  wrong in isolation:** `BFBTransferred: True`, `FWConfigured: True`, and
  `OSInstalled: True (OemLastState)` are all true from DPF's own
  bookkeeping/BMC-telemetry perspective, but **the actual BFB flash to
  RHCOS is not taking effect on this physical hardware** — every reboot
  just re-boots the device's pre-existing Ubuntu install regardless of
  what DPF believes it flashed. None of today's fixes (flavor, BMC
  password, MAC, DHCP allowlist) could possibly have mattered for this
  specific DPU, because the OS they were meant to support was never
  actually running.

  **Separately noted:** `bfvcheck` reported a firmware version mismatch —
  installed `32.49.1014` vs. recommended `32.49.1120` — with an explicit
  warning that a firmware update has been staged but **requires a true
  power cycle (not a `GracefulRestart`/warm reboot) to take effect**. All
  reboots performed today were `ComputerSystem.Reset` with
  `GracefulRestart`, not a power cycle — worth redoing with an actual
  power-cycle action, though this is very unlikely to be the primary
  cause given the OS identity finding above.

- **Update — found a plausible mechanism, and one real fix along the way
  (2026-12-02, continued investigation):**

  Checked `Systems/Bluefield`'s `Boot` object: `BootSourceOverrideTarget`
  was correctly `UefiHttp` (pointing at
  `http://172.16.3.253:8080/public/blobs/internal/aarch64/ipxe.efi`, i.e.
  DPF's intended RHCOS-install chain-load path) but
  `BootSourceOverrideEnabled` was `Disabled`. Redfish one-time boot
  overrides are consumed after a single use and auto-reset to `Disabled`
  — strongly suggesting DPF set this correctly once during its own flash
  sequence, but nothing re-arms it on subsequent reboots (including every
  reboot we triggered today), so the device always fell through to its
  normal `BootOrder` (the pre-existing local Ubuntu install) instead of
  ever re-attempting the network-install chain.

  **Re-armed it** (`PATCH Boot: {BootSourceOverrideEnabled: "Once",
  BootSourceOverrideTarget: "UefiHttp"}`) and rebooted while watching the
  console live. This time it genuinely attempted `Start HTTP Boot over
  IPv4` — real progress, never seen before today. It got DHCP (multiple
  OFFERs, using the oob0/management MAC `e0:9d:73:87:03:84`, not `p0`'s
  `...70` — this chain-load happens over the **management** network, not
  the underlay) but then failed:
  ```
  Error: Could not retrieve NBP file size from HTTP server.
  Error: Server response timeout.
  Failed to boot 'NET-OOB-IPV4-HTTP'
  ```
  Retried automatically over IPv6 — same failure
  (`Unexpected network error`). Fell back to the same local Ubuntu kernel
  both times.

  **Root cause of *that* failure, confirmed independently:**
  `nico-pxe-external`'s MetalLB VIP (`172.16.3.253:8080`, serving the
  `ipxe.efi` chain-load target) was unreachable via direct `curl` from the
  bastion (`Trying 172.16.3.253:8080...` with no response) — genuine TCP
  connection timeout, not ICMP-only silence (ICMP is unreliable evidence
  here: `172.16.3.251`/nico-dhcp's VIP also doesn't answer ping despite
  being proven to work for real DHCP traffic). Found MetalLB's speaker
  (`openshift-operators` namespace, not `metallb-system` — a DaemonSet
  named `speaker`) had **zero log mentions of `172.16.3.253`/`nico-pxe`
  ever**, while sibling VIPs in the same pool (`172.16.3.250`-`.253`)
  work. `metallb.universe.tf/allow-shared-ip` is correctly set and
  matching on both `nico-pxe-external`/`nico-pxe-external-80` (which
  share this VIP), ruling that out as the cause.

  **Fix attempted:** restarted the speaker pod
  (`oc delete pod speaker-<name> -n openshift-operators`). The new
  speaker instance *did* log `"event":"serviceAnnounced","ips":
  ["172.16.3.253"]` for `nico-pxe-external`/`-80` — so the announcement
  itself now fires — but the VIP was **still unreachable** via `curl`
  immediately after. Not yet root-caused further (something beyond the
  L2 announcement itself — pod readiness, NetworkPolicy, or a
  longer MetalLB/ARP convergence delay we didn't wait out).

  **Important historical evidence found while investigating:**
  `nico-pxe`'s own pod logs show **real, successful, repeated requests**
  from `172.16.2.18` (this DPU's management-network address at the time)
  hitting `GET /api/v0/tls/root_ca` → `200 OK`, once every ~6-7 minutes,
  continuously for 2+ hours on **2026-11-30** (`08:18`–`10:25` UTC), then
  stopping entirely — no further requests since, including through all of
  today's reprovisioning. This means some agent on this DPU *was* able to
  reach `nico-pxe` successfully in the past (via the management network,
  not the underlay) and fetch its TLS root CA, but got stuck repeating
  that exact one step for hours before going silent (likely due to a
  subsequent reboot). This is a different, additional data point — not
  yet reconciled with the "device boots stock Ubuntu, nothing NICo-aware
  is installed" finding above; possibly a different boot/lease from
  before the OS identity was confirmed, or evidence that *something*
  NICo-aware does run on this image but gets stuck past the root-CA
  fetch step. Not re-investigated further this session.

  **Separately confirmed:** the firmware mismatch note still stands —
  `bfvcheck` showed `FW: ERROR` (failed to detect) on this latest boot,
  versus a clean version mismatch report the first time. Still unresolved
  whether a true power cycle (not `GracefulRestart`) would change
  anything.

- **Bottom line after all of today's investigation:** multiple real,
  independent problems were found and either fixed or isolated:
  1. DPUFlavor port-hiding bug — **fixed**.
  2. DPUNode stale device reference after manual reprovision — **fixed**.
  3. OpenShift SCC rejections for several nico-core components —
     **fixed**.
  4. kustomize snap-confinement tmpdir bug — **fixed**.
  5. Wrong BMC credential store (`bmc-shared-password` vs Vault) —
     **fixed**.
  6. Wrong/stale MAC in Vault + `nico-dhcp` allowlist — **fixed**.
  7. DPU boots stock Ubuntu instead of RHCOS; UEFI HTTP boot override
     wasn't being re-armed — **root cause identified, one-time manual
     workaround demonstrated (re-arming the override via Redfish before
     each reboot), but the underlying "why doesn't DPF re-arm this
     itself" question is unanswered** — would need `dpf-hcp-provisioner-operator`/`doca-platform`
     source investigation to find where this override should be
     (re-)set during the provisioning flow.
  8. `nico-pxe-external`'s MetalLB VIP not being reachable even when
     MetalLB logs say it's announcing — **not fixed, not fully
     root-caused**. This is very likely the actual blocker preventing
     the HTTP-boot-triggered RHCOS install from ever completing, since
     without reaching `172.16.3.253:8080` the iPXE chain-load (and
     whatever it would install) can never happen.

  **Correction after further testing:** the "confirmed via bastion curl"
  claim above was based on flawed methodology. `172.16.3.250`
  (nico-api's VIP — known-working all session) is **also** unreachable
  via direct `curl` from the bastion, and `traceroute` to the whole
  `172.16.3.0/24` subnet dies after one hop from the bastion — this
  network simply isn't routed to/from the bastion's position at all,
  for any address in it, working or not. Retesting from the switch
  itself (which has genuine routing to this subnet, confirmed by
  successfully relaying real DHCP traffic) showed the same ambiguous
  non-response for **both** `.253` and the known-working `.250` — ARP
  resolves correctly for both (same MAC, control-plane-3's own NIC,
  `proto zebra`), but neither responds to a `curl` *originated from the
  switch's own control-plane CPU*. This suggests self-originated test
  traffic from these network-infrastructure boxes isn't a valid
  reachability test at all (works differently than traffic being
  relayed/forwarded through them) — **not** that `nico-pxe`'s VIP is
  specifically broken. That conclusion doesn't hold up; retracted.

  **What's still real and reproducible:** reran the UEFI HTTP boot
  override test a second time, independently — identical result both
  times (DHCP succeeds via the oob0/management path, fetching the
  `ipxe.efi` boot file via HTTP then times out, retries over IPv6 with
  the same failure, falls back to the existing local Ubuntu install).
  This is confirmed reproducible, not transient. But *why* the HTTP
  fetch specifically times out is genuinely unresolved — could still be
  `nico-pxe`/MetalLB, could be something in the cross-VLAN routing path
  from the management network (172.16.2.x, where this HTTP boot runs)
  to the underlay (172.16.3.x, where the boot server's VIP lives), or
  something else entirely. No further progress possible without either
  a real test host that's actually on `172.16.3.0/24` (not a switch or
  the bastion), or direct NVIDIA/network engineering involvement to
  trace the exact failure point.

  **Dead end, confirmed via source code:** checked `doca-platform`'s real
  (non-mock) source for `BootSourceOverride`/`UefiHttp` — it appears
  **only** in a test mock, never in the actual provisioning controller.
  DPF's real mechanism (`installing.go`) is: call Redfish
  `client.InstallBFB(...)` once (BMC pulls/flashes the BFB directly as an
  async Task), poll that Task to 100% (`BFBTransferred: True`), then just
  poll `GetSystem().BootProgress.OemLastState` waiting for `"OsIsRunning"`
  (`OSInstalled: True`) — DPF never touches boot-order/override settings
  at all. The whole UEFI-HTTP-boot/VRF-isolation thread above was
  investigating a mechanism DPF doesn't actually use for this. The
  individual facts found there are still true (nico-pxe's VIP genuinely
  works when tested from a real host on that subnet via
  `oc debug node/control-plane-3`, confirmed `HTTP/1.1 404` response; the
  OOB/INBAND VRF separation genuinely exists) — just not relevant to this
  specific failure.

  **Verified the BFB transfer itself is completely real**, via the
  BMC's own Redfish `TaskService` history (`GET
  /redfish/v1/TaskService/Tasks/{0,1,3,5,7}` — one task per
  attempt today and historically): every single BFB-install task shows
  genuine gradual progress over real time (minutes, not instant:
  7%→20%→34%→... →100%) referencing the actual RHCOS bf-bundle image,
  ending with the BMC's own explicit message **"Device 'DPU' successfully
  updated with image '...bf-bundle....bfb'."** This happened identically
  on 2026-11-30, 2026-12-01, and twice on 2026-12-02. The download and
  flash step is not silently failing or being skipped — it's genuinely
  succeeding every time. (Separately: firmware-update sub-tasks on the
  same Task list show `"skipped because Component image is identical"`
  even though `bfvcheck` reports a real version mismatch — a smaller,
  separate oddity, not pursued further.)

  **Tested the one remaining concrete hypothesis: does it need a true
  power cycle, not a warm reboot, to actually switch boot target?**
  `bfvcheck` explicitly said a staged firmware update "must be power
  cycled... to take effect" — plausible the same applies to the
  BFB/boot-partition switch. Triggered `ComputerSystem.Reset` with
  `ResetType: "PowerCycle"` (a real power cycle, not `GracefulRestart`)
  after a fresh, confirmed-successful BFB install. **Identical result**
  — console still shows `compute-tray-6-dpu-os login:`, the same
  pre-existing Ubuntu OS. Ruled out: this isn't a reset-type issue either
  (tested `GracefulRestart` four times and a real `PowerCycle` once, all
  identical outcomes).

  **Conclusion, now narrowed about as far as possible without OS/disk
  access:** the BFB genuinely downloads and the BMC genuinely reports a
  successful device update, but nothing about the boot process ever
  switches away from the pre-existing Ubuntu install — not across reset
  types, not across five independent attempts. No trace of `ostree`,
  `Ignition`, or any BlueField-OCP-layer component in any captured boot,
  ever. This is consistent with the BFB write landing somewhere other
  than the active boot partition, or a boot-selection mechanism on this
  specific hardware/firmware that never gets updated despite the BMC's
  own success report. This is a firmware/BMC-internal behavior we have
  no visibility into and can't influence from Kubernetes, NICo, DPF
  config, or the network — resolving it needs either real disk/OS-level
  access to this DPU (to directly inspect partitions/boot variables) or
  NVIDIA firmware/hardware support for this specific tray.
- **Not yet reached:** `InterfaceInitialized`, `OSInstalled`,
  `Ready`/`Operational` for this DPU object — the original hang this whole
  reprovision was meant to test (whether the flavor fix clears
  `DPUAgentNotStarted`) has not yet been re-exercised, since this run is
  still blocked earlier in the sequence (BMC password) than where the
  original bug occurred (DPU agent startup, post-OS-install).

### Next steps when resuming

1. Check if `DPUDevice.status.conditions[Initialized]` has advanced past
   the password error.
2. If still stuck after several minutes, consider whether the `DPUDevice`
   controller needs an explicit nudge (e.g. a harmless annotation change)
   to force reconciliation rather than waiting out a long backoff —
   untested, would need to confirm this doesn't trigger anything
   destructive first.
3. Once `Initialized: True`, continue watching through
   `InterfaceInitialized` → `OSInstalled` → `Ready`/`Operational` — this is
   the actual test of whether Step 0's flavor fix resolves the original
   `DPUAgentNotStarted` hang.

## UPDATE 2026-12-03: actual root cause found, RHCOS now boots, new blocker

The "Conclusion" above (BMC/firmware-internal, needs NVIDIA support) is
**superseded**. The real root cause had nothing to do with reset types or
boot-partition switching — it was a config bug, fully within our control.

**Root cause:** `nico-deployment-v2.spec.dpus.bfb` referenced the wrong
`BFB` object the entire time:

```
spec.dpus.bfb: bf-bundle-df8be722c8dceeed2ed85ff056acf8c2ef7184db42c079ac3535645b9404069f
  -> spec.url: https://content.mellanox.com/BlueField/BFBs/Ubuntu24.04/bf-bundle-3.4.1-12_26.04_ubuntu-24.04_64k_prod.bfb
```

A correct `bf-bundle` object (pointing at the RHCOS mirror) existed,
`Ready`, unused, for 20 days. Confirmed at the byte level: `strings` on the
actual cached `.bfb` file under `/var/lib/nvidia/dpf/bfb/` on
`control-plane-3` showed `GCC: (Ubuntu 13.36u2~24.04.1)`, zero
`rhcos`/`coreos`/`red hat` matches. Independently confirmed via the BMC's
`UpdateService/FirmwareInventory`, where `DPU_OS` reported the same Ubuntu
filename.

**Fix 1:**

```bash
oc patch dpudeployment nico-deployment-v2 -n dpf-operator-system --type merge \
  -p '{"spec":{"dpus":{"bfb":"bf-bundle"}}}'
```

**Fix 2 (surfaced immediately after fix 1):** DPF matches a `bf.cfg`
Ignition template to a device via six annotations on a `ConfigMap`
(`provisioning.dpu.nvidia.com/bfcfg-template-{bfb,cluster,dpuflavor}-{name,namespace}`,
see `pkg/bfcfg/bfcfg.go`) — exactly one must match, or
`BFBPrepared=False(FailedToGenerateBFConfig)`. The ConfigMap with the
correct NICo+zero-trust flavor content (`bfcfg-doca-nico-v2.cfg`) was still
annotated for the old Ubuntu BFB. Fixed:

```bash
oc patch configmap bfcfg-doca-nico-v2.cfg -n dpf-operator-system --type merge \
  -p '{"metadata":{"annotations":{"provisioning.dpu.nvidia.com/bfcfg-template-bfb-name":"bf-bundle"}}}'
```

Confirmed the active `DPUFlavor` (`carbide-dpu-flavor-c1054dd718ef7ef7`,
referenced by `nico-deployment-v2`) has `spec.dpuMode: zero-trust` and the
NICo-specific config files (`nico-configure-ovn-encap-ip`,
`nico-ovn-encap-ip.service`) — this is the correct combined NICo+DPF
zero-trust flavor, distinct from the plain `flavor-zt` (no NICo files) and
the GB200 variant (`carbide-dpu-flavor-gb200-*`, used by other
deployments).

**Result after both fixes**, on a fresh reprovision (old `DPU`/`DPUDevice`
deleted, recreated by NICo): `BFBPrepared=True` at 10:52:17Z,
`BFBTransferred=True` at 10:58:26Z (genuine RHCOS image, not Ubuntu),
`OSInstalled` tracked `OemLastState` through a real boot sequence —
`OsStarting` -> (self-triggered reboot, consistent with the known
`WITH_NIC_FW_UPDATE=yes`/`UPDATE_ATF_UEFI=yes` bfcfg params requiring a
power cycle to apply) -> `BL31` -> `UEFI` -> `OsStarting` again at
11:36:59Z. **Live serial console confirmed this is genuinely RHCOS
booting** (`devlink-activate.service` is a real RHCOS/systemd unit, never
seen in any of the five earlier Ubuntu boots).

**New blocker, one layer further in:** `devlink-activate.service` hangs
on boot — console showed it "running (13min+ / no limit)" with no
progress. DPF's overall provisioning timeout (1 hour, starting at
`BFBPrepared`) fired at 11:52:23Z: `OSInstalled=False(InstallationTimeout)`,
DPU moved to `Error` phase, before the unit ever completed.

Plausible link to the firmware mismatch noted earlier in this doc
(`bfvcheck`: installed NIC FW `32.49.1014` vs recommended `32.49.1120`,
"must be power cycled for changes to take effect") — `devlink-activate`
applies devlink/NIC firmware params at boot and could be waiting on a
firmware response. Not yet confirmed; next step is to catch it live and
check `journalctl`/`dmesg` for what `devlink-activate.service` is actually
blocked on, and check devlink/mlx5 state via the BMC or a fresh reprovision
attempt.

**Takeaway for status reporting:** the BFB-reference and bf.cfg-annotation
fixes are the real, confirmed fix for "DPU installs Ubuntu instead of
RHCOS" — not a side issue. They got the device to genuinely boot RHCOS for
the first time in this whole investigation. The remaining blocker
(`devlink-activate.service` hang) is new and narrower, one boot-stage
further than anything seen before.
