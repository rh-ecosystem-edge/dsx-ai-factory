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

BGP is used in the DPU data plane. The dev-preview site chart advertises NICo service
VIPs with MetalLB L2/ARP on the management subnet; if a managed-DPU host must
reach those VIPs through the fabric, the network team must provide an
equivalent routed path from the Admin overlay to the VIP subnet.

The flat model assumes NICo is the only DHCP server reachable to provisioning
targets. If another DHCP server must remain on the existing LAN, place the
targets on a dedicated provisioning VLAN and relay UDP 67/68 from that VLAN's
gateway to the `nico-dhcp` VIP. Set the matching `networks` prefix to the full
provisioning subnet.

The diagram below illustrates the network connectivity between components;
the sections that follow detail each layer.

![Network traffic flows](/images/network-traffic.svg)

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
- Host BMC, DPU BMC, and DPU OOB interfaces issuing DHCP discovery on UDP
  67/68 during discovery and provisioning.
- For hosts booting through a plain NIC (zero-DPU hosts or DPUs in NIC mode),
  the host provisioning interface issuing DHCP discovery on UDP 67/68 and
  receiving a lease that points it to the `nico-pxe` VIP for iPXE boot.
- AI Factory targets fetching iPXE boot artifacts from `nico-pxe` over HTTP
  (TCP 80 and the alternate TCP 8080 service port), and later resolving DNS
  and synchronizing time through the `unbound` and `nico-ntp` VIPs.

Managed-DPU hosts are an important exception to the flat provisioning model.
Their host firmware boots through the DPU host-facing PF, the DPU answers DHCP
locally, and PXE/DNS/NTP traffic reaches the NICo service VIPs through the
Admin VXLAN overlay on the DPU `p0` uplink. The host OS therefore does not need
a flat provisioning subnet, DHCP relay, or direct L2 adjacency to `nico-dhcp`.

**Prereq steps:**

- In the flat topology, place the OpenShift primary interface, BMCs, DPU OOB
  interfaces, and HostInband provisioning NICs on one L2 subnet. If the
  dedicated provisioning-VLAN fallback is used, place only the targets on that
  VLAN. Keep the OpenShift `api`, `api-int`, and `*.apps` records on the
  cluster's existing primary endpoint.

- Enable PXE/iPXE in each target's firmware or UEFI boot order. In the flat
  topology, DHCP broadcasts reach `nico-dhcp` directly; if a target is behind
  a router, configure DHCP relay to the `nico-dhcp` VIP while preserving
  `giaddr`. The matching `networks` prefix must span the full subnet, and the
  provisioning broadcast domain must contain no other DHCP server.

- Permit target access to DHCP UDP 67/68, PXE/iPXE HTTP TCP 80/8080, DNS
  UDP/TCP 53, NTP UDP 123, and NICo API HTTPS TCP 443; permit NICo Redfish
  HTTPS TCP 443 to BMC and DPU OOB interfaces.

- Reserve a MetalLB L2 VIP pool plus any static BMC, host, or DPU OOB
  addresses, and exclude all of them from every other DHCP scope. For clients
  outside this subnet, use the standard OpenShift ingress/Route path rather
  than a same-subnet MetalLB L2 VIP.

MetalLB L2 makes the service VIPs reachable to clients on the management
subnet, including DPU OOB interfaces. It does not, by itself, make those VIPs
routable from the DPU Admin overlay. For DPU-backed Admin boot, see the
service-VIP reachability prerequisite in the DPU/EVPN section below.

**What NICo will do:**

- Allocate approved addresses and return lease options that direct HostInband
  targets to the `nico-pxe` boot service, and configure DPU-local DHCP for
  managed-DPU hosts.
- Serve iPXE boot artifacts, DNS, and NTP from the configured VIPs.
- Advertise those VIPs with MetalLB L2/ARP on the primary management subnet.
- Discover and manage BMCs through Redfish.
- Manage BMC and UEFI credentials.
- Manage DPU out-of-band access for firmware and provisioning workflows.
- Expose NICo APIs and UIs through standard OpenShift Routes where external
  access is required.

`metallb.vips.api` is NICo's agent-facing API VIP. It is not the OpenShift
`api` endpoint and should not replace the cluster's existing API DNS record.

### Upstream references

- [Network Prerequisites](https://github.com/rh-ecosystem-edge/infra-controller/blob/v2.4.0-ocp3/docs/getting-started/prerequisites/network.md)
- [BMC and Out-of-Band Setup](https://github.com/rh-ecosystem-edge/infra-controller/blob/v2.4.0-ocp3/docs/getting-started/prerequisites/bmc-oob-setup.md)
- [IP and Network Configuration](https://github.com/rh-ecosystem-edge/infra-controller/blob/v2.4.0-ocp3/docs/provisioning/ip-and-network-configuration.md)
- [Boot Interfaces and DPU Modes](https://github.com/rh-ecosystem-edge/infra-controller/blob/v2.4.0-ocp3/docs/provisioning/boot-interfaces-and-dpu-modes.md)

## 2. DPU/EVPN data-plane underlay

**Traffic served:**

- PXE/iPXE, DNS, NTP, and NICo API traffic for a host that boots through a
  managed DPU on the FNN Admin overlay.
- BGP EVPN route exchange between each DPU VTEP and the fabric.
- VXLAN-encapsulated tenant traffic between DPUs and the routed fabric.
- North-south tenant traffic after an instance is allocated.

**Prereq steps:**

- Keep the high-speed data-plane fabric separate from the OpenShift primary
  management/provisioning uplink. Cable each DPU `p0` uplink to the ToR—normal
  managed-host PXE depends on it—and use `p1` as the redundant uplink when
  available. Configure the ToR to accept the DPU eBGP/EVPN sessions.
- Reserve non-overlapping ranges for every DPU/EVPN pool, plus one
  `datacenterAsn` for native route-targets in the form
  `<datacenterAsn>:<vni>`.
- Enable the FNN Admin VPC with a fixed Admin VNI outside `vpcVni` and
  `externalVpcVni`. Agree its route-target import/export policy with the
  fabric owner, including import of the route-target carrying the NICo service
  VIPs and export of an Admin route-target.
- Ensure bidirectional reachability between the Admin overlay and the
  `nico-pxe`, `unbound`, `nico-ntp`, and `nico-api` VIP prefixes. Fabric BGP
  route distribution or an operator-managed static route is required; a
  MetalLB L2 advertisement alone is not sufficient.
- Size every VTEP-to-VTEP path for VXLAN overhead, typically 1600 bytes or
  larger; confirm the fabric has a defined BUM-traffic mechanism; and keep the
  physical switch-side underlay static.

**What NICo will do:**

- Create the FNN Admin VPC and attach the Admin network segments to it.
- Configure DPU-local DHCP for the host-facing PF.
- Configure each DPU as a VTEP and establish its data-plane BGP session when
  that DPU is provisioned.
- Allocate loopback, DPU-loopback, secondary-VTEP, VNI, VLAN, and ASN
  resources from the reserved pools.
- Form native route-targets from `datacenterAsn` and the allocated VNI.
- Apply the agreed EVPN route-target import/export profiles.
- Optionally reprogram supported Spectrum switch ports through
  `spectrum-fabric` when a host moves from provisioning to tenant service.

### Upstream references

- [VPC Network Virtualization](https://github.com/rh-ecosystem-edge/infra-controller/blob/v2.4.0-ocp3/docs/manuals/vpc/vpc_network_virtualization.md)
- [DPU Configuration](https://github.com/rh-ecosystem-edge/infra-controller/blob/v2.4.0-ocp3/docs/dpu-management/dpu_configuration.md)
- [DPU Lifecycle Management](https://github.com/rh-ecosystem-edge/infra-controller/blob/v2.4.0-ocp3/docs/dpu-management/dpu-lifecycle-management.md)
- [VNI Resource Pools](https://github.com/rh-ecosystem-edge/infra-controller/blob/v2.4.0-ocp3/docs/manuals/vpc/vni_resource_pools.md)
- [IP Resource Pools](https://github.com/rh-ecosystem-edge/infra-controller/blob/v2.4.0-ocp3/docs/manuals/networking/ip_resource_pools.md)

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

### Upstream references

- [Network Isolation](https://github.com/rh-ecosystem-edge/infra-controller/blob/v2.4.0-ocp3/docs/manuals/network_isolation.md)
- [VPC Routing Profiles](https://github.com/rh-ecosystem-edge/infra-controller/blob/v2.4.0-ocp3/docs/manuals/vpc/vpc_routing_profiles.md)
- [BGP Peering](https://github.com/rh-ecosystem-edge/infra-controller/blob/v2.4.0-ocp3/docs/manuals/networking/bgp_peering.md)
- [Flat VPCs and Zero-DPU Hosts](https://github.com/rh-ecosystem-edge/infra-controller/blob/v2.4.0-ocp3/docs/manuals/vpc/flat_vpcs_zero_dpu.md)
