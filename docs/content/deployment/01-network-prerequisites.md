---
title: "Network prerequisites (BGP fabric)"
weight: 2
description: "Reference network design for a NICo site: underlay, management, provisioning, and tenant planes."
---

A NICo site runs on four distinct network planes: a routed BGP EVPN-VXLAN
underlay, a management network, a provisioning network, and a tenant
(VNI) plane. For each plane, this page lists the traffic it carries, then
splits configuration into:

- **Prereq steps** — done directly on switches, BMCs, or other systems
  outside NICo's control, by the network/infra team, before or alongside
  site installation.
- **What NICo will do** — performed automatically, later, by NICo's
  control plane or its installer tooling, once the manual prerequisites
  and the corresponding `site-core-definitions.yaml` values are supplied.

> Before any switch change in the sections below: open a console session
> as a fallback, checkpoint the running config, and apply with a timeout
> so the switch auto-reverts if connectivity is lost (on Cumulus/NVUE:
> `nv config checkpoint`, then `nv config apply --timeout <seconds>`
> followed by `nv config apply confirm` and `nv config save`).

## 1. The underlay

**Traffic served:**

- EVPN control-plane route exchange (MAC/IP routes per VNI, route-target
  import/export between VRFs) between leaf and spine.
- VXLAN-encapsulated tenant data-plane traffic, VTEP-to-VTEP, across racks.
- BGP session between the management cluster (via MetalLB) and the ToR,
  used to advertise NICo's service VIPs as routed host routes.

**Prereq steps:**

- Bring up an IP-routed leaf-spine underlay, EVPN-VXLAN capable on every
  switch in scope, before site installation.
- Reserve and hand off non-overlapping address ranges for `pools.loIP`
  (loopback), `pools.vpcDpuLo` (DPU loopback), and
  `pools.secondaryVtepIp` (secondary VTEP), routable across the underlay.
- Reserve and hand off `pools.vni`, `pools.vpcVni`,
  `pools.externalVpcVni`, and `pools.vlanId` ranges, not colliding with
  any other use on the fabric.
- Reserve and hand off an ASN block for `pools.fnnAsn`, disjoint from
  the underlay's own ASNs and any upstream peering.
- Configure each ToR as a BGP neighbor for MetalLB: accept a session at
  each entry in `metallb.bgp.peers` (`peerAddress`/`peerASN`) from the
  cluster's `metallb.bgp.localASN`.
- If `dpuPolicy: manage`: each DPU peers with the ToR as its own VTEP over
  a separate eBGP session, independent of MetalLB's — reserve it a
  distinct ASN range and configure the ToR to accept that session too.
- If cross-VPC or external routing is needed (`fnn` block): agree the
  route-target asn:vni scheme with whoever owns the fabric's other VRFs.
- Size the underlay MTU for VXLAN encapsulation overhead (~50 bytes) end
  to end — 1600+ or jumbo frames, consistently on every link a VTEP-to-VTEP
  path can cross. Undersized MTU shows up later as opaque tenant-traffic
  failures, not a clear error.
- Confirm the fabric's EVPN implementation has a defined mechanism for
  BUM (broadcast/unknown-unicast/multicast) traffic — ingress replication
  is the common default; multicast-based underlay replication is the
  alternative if already in use elsewhere on the fabric.

**What NICo will do:**

- Allocating individual loopback/VTEP addresses, VNIs, and per-rack ASNs
  to hosts, DPUs, and VPCs from the reserved pools, as instances are
  created.
- Configuring MetalLB's side of the BGP session (`localASN`, peer
  parameters) and maintaining the peering once installed.
- Programming EVPN route-target import/export per VPC/VRF from
  `fnn.routingProfiles`, once the asn:vni pairs are supplied.

## 2. The management network

**Traffic served:**

- Management cluster → BMC: Redfish/HTTPS, used by `nico-core` /
  `site-explorer` for hardware discovery and lifecycle operations.
- BMC → `nico-dhcp`: DHCP, only for BMCs using dynamic/retained
  addressing.
- Management cluster → switch: NVUE REST API, when the `spectrum-fabric`
  provider is in use.

**Prereq steps:**

- Create a dedicated VLAN/subnet whose only members are BMC/iDRAC NICs
  and the management cluster's own subinterface — no other device, and
  no other DHCP server, on this broadcast domain.
- Apply an NMState `NodeNetworkConfigurationPolicy` giving the
  management cluster a subinterface onto this VLAN — scoped by
  `nodeSelector` to the specific node(s) actually cabled to it, not the
  whole cluster.
- Configure DHCP relay on this VLAN's SVI, forwarding to `nico-dhcp`'s
  VIP with `giaddr` set — unless every BMC at the site will use `fixed`
  addressing. The matching `networks` entry's `prefix` must span this
  VLAN's whole subnet, not a dynamic-allocation slice (Core matches on
  `giaddr` falling inside `prefix`; use `reserveFirst` for static space).
- For any BMC intended to use `fixed` addressing: set that static IP on
  the BMC's own NIC. NICo does not push configuration onto a BMC's
  network interface.
- If using `spectrum-fabric`: ensure a routed/VLANed path exists from
  the management cluster to each switch's management interface.

**What NICo will do:**

- Serving DHCP, from the `networks.bmc` pool, to any BMC left on
  dynamic/retained addressing.
- Resolving, per `expected_machine` entry, whether a host's effective
  BMC IP is `fixed`, `retained`, or `dynamic`, and pinning the `retained`
  address once first observed.
- Calling Redfish against the resulting BMC addresses for discovery and
  lifecycle management, and NVUE against switch management addresses
  when `spectrum-fabric` is enabled.

## 3. The provisioning network

**Traffic served:**

- AI Factory node → `nico-dhcp`/`nico-pxe`: DHCP and PXE boot during
  discovery and OS installation.
- AI Factory node → `unbound`: DNS resolution during provisioning.
- AI Factory node → `nico-ntp`: time sync during provisioning.

**Prereq steps:**

- Create one provisioning VLAN per rack; set node provisioning ports to
  access mode on it. For a single switch pair, one stretched VLAN with
  VRR (or equivalent) as gateway is sufficient; for a multi-rack fabric,
  either stretch the VLAN via EVPN or run a separate VLAN with its own
  SVI per rack.
- Trunk the management cluster's uplink to carry the provisioning
  VLAN(s), and apply an NMState subinterface — scoped by `nodeSelector`
  to the node(s) cabled to that uplink — placing the cluster on it.
- Configure DHCP relay on every provisioning VLAN's SVI, forwarding to
  `nico-dhcp`'s VIP with `giaddr` set. Not needed only in the degenerate
  single-switch-pair case above, if the management cluster's
  provisioning subinterface is itself L2-adjacent to the nodes (same
  broadcast domain) — there, broadcasts reach the VIP directly. Any
  multi-rack or routed topology needs relay. As with the BMC network
  above, each provisioning VLAN's `networks` entry needs a `prefix`
  spanning its whole subnet, not just a dynamic sub-range.
- Decide and reserve `metallb.vipPool` and the individual
  `metallb.vips` addresses (`api`, `pxe`, `dns`, `dhcp`, one per
  `nico-ntp` replica). Omit the `vips` block entirely on a cloud-backed
  cluster (e.g. ROSA), where the cloud provider's own LoadBalancer
  controller would otherwise conflict with MetalLB.
- If the provisioning VLAN rides a secondary/dedicated NIC (`nodeNetwork`
  set, rather than VIPs on the cluster's primary network): patch the
  cluster to OVN-Kubernetes local-gateway mode before installing MetalLB. OVN-Kubernetes's default gateway mode routes external traffic through its own pipeline
  rather than the host's kernel routing table, which breaks ARP/route
  symmetry for a VIP bound to a non-primary interface. This is a
  cluster-wide change with a brief (~30-60s) network disruption on every
  node, and no other step in this guide applies it. Confirmed required in
  practice — verify VIP reachability after site-infra install and apply it
  if VIPs don't announce.

**What NICo will do:**

- Serving DHCP/PXE/DNS/NTP to nodes from the configured VIPs.
- Advertising those VIPs over the BGP session established under
  [The underlay](#1-the-underlay).
- Removing a node's access-VLAN membership and reprogramming its switch
  port onto the tenant VNI automatically, via `spectrum-fabric`, once an
  instance is allocated to it — NVUE REST API on Spectrum hardware only;
  confirm availability for your NICo version before relying on it.

## 4. The tenant (VNI) plane

**Traffic served:**

- North-south traffic for an allocated tenant instance, VXLAN-encapsulated
  from the host/DPU VTEP to the fabric, identified by the instance's VPC
  VNI.
- Optional VPC-to-VPC or VPC-to-external routing, via EVPN route-target
  import/export, when `fnn` is configured.

**Prereq steps:**

- Choose `dpuPolicy` (`manage` vs `ignore`) for the site.
- If enabling stateful ACLs (`networkSecurityGroup`): ensure HBN ≥ 2.3
  is running on every DPU — a software/firmware prerequisite, not a
  switch configuration step.

**What NICo will do:**

- Allocating a VNI/VPC-VNI to each VPC/subnet from the pools reserved
  under [The underlay](#1-the-underlay).
- Reprogramming a node's switch port from the provisioning VLAN to the
  tenant VNI automatically via `spectrum-fabric`, with no manual
  switch-side step at allocation time — Spectrum/NVUE-specific; on other
  switch vendors, or older NICo versions without this provider, plan for
  a manual or custom-automated equivalent instead.
- Terminating the VTEP on the DPU (`dpuPolicy: manage`) or in software
  (`dpuPolicy: ignore`), applying route-target import/export per
  `fnn.routingProfiles`, and enforcing stateful ACLs when configured.
