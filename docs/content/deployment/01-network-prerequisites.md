---
title: "Network prerequisites"
weight: 2
description: "Dev-preview network design: one flat management/provisioning network and a separately prepared DPU/EVPN data plane."
---

This is the network design for the DSX AI Factory **dev-preview reference**.
It is sized for a single-node OpenShift management cluster, but also works for
a multi-node OpenShift cluster. The design has two distinct domains:

- A **flat management and provisioning network** on the OpenShift primary NIC.
- A **DPU/EVPN data plane** on separate high-speed fabric ports, configured
  when DPUs are provisioned as VTEPs.

This design deliberately avoids a second management NIC, a tagged API VLAN,
an NMState subinterface, and the OVN-Kubernetes local-gateway patch. BGP is
used only in the DPU data plane; the management and provisioning network does
not use MetalLB BGP peering.

The flat model assumes NICo is the only DHCP server reachable to provisioning
targets. If another DHCP server must remain on the existing LAN, place the
targets on a dedicated provisioning VLAN and relay UDP 67/68 from that VLAN's
gateway to the `nico-dhcp` VIP. Set the matching `networks` prefix to the full
provisioning subnet. This fallback still requires no second NIC, API VLAN,
NMState policy, or OVN patch.

For each layer below, configuration is split into:

- **Prereq steps** — manual work by the network or infrastructure team before
  or alongside site installation.
- **What NICo will do** — automated by NICo after the prerequisites and the
  corresponding `site-core-definitions.yaml` values are supplied.

## 1. Management and provisioning network

**Traffic served:**

- Administrator access to the OpenShift API, console, and Routes.
- NICo to BMC/iDRAC/iLO interfaces for Redfish discovery and lifecycle
  management.
- NICo to DPU out-of-band management interfaces.
- AI Factory host and DPU provisioning interfaces issuing DHCP discovery on
  UDP 67/68 during discovery and provisioning.
- NICo returning DHCP leases that point targets to the `nico-pxe` VIP for
  iPXE boot.
- AI Factory targets fetching iPXE boot artifacts from `nico-pxe` over HTTP
  (TCP 80 and the alternate TCP 8080 service port), and later resolving DNS
  and synchronizing time through the `unbound` and `nico-ntp` VIPs.

**Prereq steps:**

- In the flat topology, place the OpenShift primary interface, BMCs, DPU OOB
  interfaces, and host provisioning interfaces on one L2 subnet. If the
  dedicated provisioning-VLAN fallback is used, place only the targets on that
  VLAN. Keep the OpenShift `api`, `api-int`, and `*.apps` records on the
  cluster's existing primary endpoint.

- Enable PXE/iPXE in each target's firmware or UEFI boot order. In the flat
  topology, DHCP broadcasts reach `nico-dhcp` directly; if a target is behind
  a router, configure DHCP relay to the `nico-dhcp` VIP while preserving
  `giaddr`. The matching `networks` prefix must span the full subnet, and the
  provisioning broadcast domain must contain no other DHCP server.

- Permit target access to DHCP UDP 67/68, PXE/iPXE HTTP TCP 80/8080, DNS
  UDP/TCP 53, and NTP UDP 123; permit NICo Redfish HTTPS TCP 443 to BMC and
  DPU OOB interfaces.

- Reserve a MetalLB L2 VIP pool plus any static BMC, host, or DPU OOB
  addresses, and exclude all of them from every other DHCP scope. For clients
  outside this subnet, use the standard OpenShift ingress/Route path rather
  than a same-subnet MetalLB L2 VIP.

**What NICo will do:**

- Answer target DHCP discovery, allocate the approved addresses, and return
  lease options that direct the target to the `nico-pxe` boot service.
- Serve iPXE boot artifacts, DNS, and NTP from the configured VIPs.
- Advertise those VIPs with MetalLB L2/ARP on the primary management subnet.
- Discover and manage BMCs through Redfish.
- Manage BMC and UEFI credentials.
- Manage DPU out-of-band access for firmware and provisioning workflows.
- Expose NICo APIs and UIs through standard OpenShift Routes where external
  access is required.

`metallb.vips.api` is NICo's agent-facing API VIP. It is not the OpenShift
`api` endpoint and should not replace the cluster's existing API DNS record.

## 2. DPU/EVPN data-plane underlay

**Traffic served:**

- BGP EVPN route exchange between each DPU VTEP and the fabric.
- VXLAN-encapsulated tenant traffic between DPUs and the routed fabric.
- North-south tenant traffic after an instance is allocated.

**Prereq steps:**

- Keep the high-speed data-plane fabric separate from the OpenShift cluster's primary
  management/provisioning uplink.
- Configure the ToR to accept future eBGP sessions from DPU VTEPs using
  addresses and ASNs from the reserved pools.
- Reserve non-overlapping ranges for `pools.loIP`, `pools.vpcDpuLo`, and
  `pools.secondaryVtepIp`.
- Reserve non-overlapping ranges for `pools.vni`, `pools.vpcVni`,
  `pools.externalVpcVni`, `pools.vlanId`, and `pools.fnnAsn`.
- Hand off one `datacenterAsn` for native route-targets in the form
  `<datacenterAsn>:<vni>`.
- Agree the EVPN route-target import/export scheme with the owner of any other
  VRFs on the fabric.
- Size every VTEP-to-VTEP path for VXLAN overhead, typically 1600 bytes or
  larger.
- Confirm the fabric's EVPN implementation has a defined BUM-traffic
  mechanism, such as ingress replication.
- Keep the physical switch-side underlay static; NICo does not install or
  reconfigure the base leaf-spine fabric.

**What NICo will do:**

- Configure each DPU as a VTEP and establish its data-plane BGP session when
  that DPU is provisioned.
- Allocate loopback, DPU-loopback, secondary-VTEP, VNI, VLAN, and ASN
  resources from the reserved pools.
- Form native route-targets from `datacenterAsn` and the allocated VNI.
- Apply the agreed EVPN route-target import/export profiles.
- Optionally reprogram supported Spectrum switch ports through
  `spectrum-fabric` when a host moves from provisioning to tenant service.

## 3. Tenant isolation plane

**Traffic served:**

- Isolated north-south traffic for each allocated tenant instance.
- Optional VPC-to-VPC and VPC-to-external routing.

**Prereq steps:**

- Set `dpuPolicy: manage` from day one if the site will ever use DPUs. The
  policy is a default applied when hosts are added later, not a requirement
  that a DPU already exists.
- Reserve tenant prefixes in `fabricPrefixes` and configure the FNN routing
  profiles if cross-VPC or external routing is required.
- Ensure every future DPU can run HBN 2.3 or newer before enabling stateful
  ACLs with `networkSecurityGroup`.
- Provide credentials and endpoints for UFM or NMX-C if those fabrics are
  used alongside the Ethernet data plane.
- Do not plan per-tenant switch changes; the physical fabric remains static.

**What NICo will do:**

- Allocate a VPC and VNI for each tenant from the reserved pools.
- Configure the DPU as the tenant isolation boundary.
- Apply HBN, network security groups, and route-target policies.
- Partition InfiniBand or NVLink fabrics through UFM or NMX-C when those
  integrations are configured.
- Preserve tenant isolation without requiring manual VLAN changes on the
  physical switches for each tenant.
