---
title: "Network prerequisites"
weight: 2
description: "Network planning for the Developer Preview with managed DPUs and EVPN/VXLAN."
---

In the Developer Preview reference design, NICo runs on an OpenShift
management cluster. Target hosts boot through a managed DPU. The DPU
answers host DHCP locally and carries provisioning traffic over the
Admin overlay.

## Subnets and address pools

| Network | Purpose |
|---|---|
| NICo service network | OpenShift management nodes and the MetalLB virtual IP addresses (VIPs) for the NICo API, DHCP, PXE, DNS and NTP services |
| Management / out-of-band (OOB) network | Host BMCs, DPU BMCs and DPU operating system management interfaces |
| DPU transport underlay | Address pools for DPU loopbacks and VXLAN tunnel endpoints (VTEPs) |
| Admin overlay | Host discovery and provisioning before tenant allocation |
| Tenant overlay | One or more prefixes for tenant workloads after allocation |

![Network traffic flows](/images/network-traffic.svg)

## Routing requirements

The network team provides two bidirectional paths to the NICo service
network. MetalLB advertises the VIPs locally using Layer 2 ARP.

1. **Management/OOB ↔ NICo services** — NICo reaches both BMCs over
   Redfish. The DPU operating system reaches the NICo services through
   its OOB interface. Configure **DHCP relay** on the management gateway
   to forward requests from all three interfaces to the `nico-dhcp` VIP.
2. **Admin overlay ↔ NICo services** — The fabric routes host PXE, DNS,
   NTP and API traffic from the DPU's `p0` uplink to the service VIPs and
   returns replies to the Admin overlay. This path bypasses the management
   subnet and requires no DHCP relay.

## 1. Management and provisioning network

**Network team prerequisites**

- Connect the OpenShift management nodes to the data switch through their
  primary interfaces. Reserve the service VIPs on a subnet where the
  gateway can resolve them through ARP. Exclude VIPs and static addresses
  from DHCP allocation.
- Provide the full management subnet prefix and gateway for the NICo
  `underlay` segment. Ensure the DHCP relay sets `giaddr` to an address
  in that prefix. Permit UDP 67/68 between clients and the relay, and
  UDP 67 between the relay and `nico-dhcp`.
- Collect the MAC addresses of the host BMC, DPU BMC and DPU OOB interface.
  With reserved allocation, register all three fixed addresses on the
  Expected Machine before the interfaces request leases.
- Permit Redfish HTTPS from NICo to the host and DPU BMCs on TCP 443.
- Permit the DPU OOB interface and hosts on the Admin overlay to reach
  PXE (TCP 80/8080), DNS (UDP/TCP 53), NTP (UDP 123) and the NICo agent
  API (gRPC over mTLS on TCP 443).

**What NICo will do**

- Serve relayed management DHCP requests according to the configured
  segment and reservations.
- Discover and manage the host and DPU through their BMCs using Redfish.
- Serve boot artifacts, DNS, NTP and the agent API through the configured VIPs.

### Upstream references

- [Network Prerequisites](https://github.com/rh-ecosystem-edge/infra-controller/blob/v2.4.0-ocp3/docs/getting-started/prerequisites/network.md)
- [BMC and Out-of-Band Setup](https://github.com/rh-ecosystem-edge/infra-controller/blob/v2.4.0-ocp3/docs/getting-started/prerequisites/bmc-oob-setup.md)
- [IP and Network Configuration](https://github.com/rh-ecosystem-edge/infra-controller/blob/v2.4.0-ocp3/docs/provisioning/ip-and-network-configuration.md)
- [Boot Interfaces and DPU Modes](https://github.com/rh-ecosystem-edge/infra-controller/blob/v2.4.0-ocp3/docs/provisioning/boot-interfaces-and-dpu-modes.md)

## 2. DPU/EVPN data-plane underlay

**Network team prerequisites**

- Connect each DPU's `p0` to a routed top-of-rack (ToR) switch port.
  Normal PXE boot requires `p0`. Use `p1` for redundancy where available.
- Enable IPv6 link-local connectivity and eBGP unnumbered on DPU-facing
  ports. Configure IPv4 unicast and L2VPN EVPN peering with the ToR.
  Permit BGP on TCP 179 and VXLAN on UDP 4789 between the respective peers.
- Verify VTEP reachability and allow for VXLAN overhead across the full
  path. For a 1500-byte overlay, plan an underlay MTU of at least 1600 bytes.
- Reserve one `loIP` address and one `fnnAsn` per DPU. Size `vpcDpuLo`
  for one loopback per participating VPC and DPU pair.
- Agree on the datacenter ASN, VLAN and VNI pools, Admin prefix and
  gateway. Reserve a fixed Admin VNI outside the allocation pools.
- Configure the fabric to advertise service routes to the Admin VRF and
  import Admin host routes for the return path. Coordinate route targets
  with the site administrator for the
  [NICo site configuration](../11-site-infra/#site-values).

**What NICo will do**

- Create the configured FNN Admin VPC and attach the Admin network.
- Allocate DPU addresses, ASNs, VLANs and VNIs from the configured pools.
- Configure each managed DPU as a VTEP, establish BGP sessions and apply
  the EVPN route-target policies.
- Configure local DHCP on the DPU's host-facing physical function (PF)
  to supply the host's Admin address and boot options.

### Upstream references

- [VPC Network Virtualization](https://github.com/rh-ecosystem-edge/infra-controller/blob/v2.4.0-ocp3/docs/manuals/vpc/vpc_network_virtualization.md)
- [DPU Configuration](https://github.com/rh-ecosystem-edge/infra-controller/blob/v2.4.0-ocp3/docs/dpu-management/dpu_configuration.md)
- [DPU Lifecycle Management](https://github.com/rh-ecosystem-edge/infra-controller/blob/v2.4.0-ocp3/docs/dpu-management/dpu-lifecycle-management.md)
- [VNI Resource Pools](https://github.com/rh-ecosystem-edge/infra-controller/blob/v2.4.0-ocp3/docs/manuals/vpc/vni_resource_pools.md)
- [IP Resource Pools](https://github.com/rh-ecosystem-edge/infra-controller/blob/v2.4.0-ocp3/docs/manuals/networking/ip_resource_pools.md)

## 3. Tenant isolation plane

**Network team prerequisites**

- Reserve tenant prefixes for `fabricPrefixes` and agree on the isolation
  policy for tenant VPCs. Keep management access restricted to authorized
  endpoints.
- Verify that participating DPUs support HBN 2.3 or later before enabling
  stateful ACLs.
- If the site uses InfiniBand or NVLink, provide the endpoints and
  credentials for the corresponding UFM or NMX-C integration.

**What NICo will do**

- Allocate a VNI for each VPC and configure the managed DPU to enforce
  tenant isolation.
- Apply the configured network security groups and route-target policies.
- Partition InfiniBand or NVLink fabrics through UFM or NMX-C when those
  integrations are enabled.

### Upstream references

- [Network Isolation](https://github.com/rh-ecosystem-edge/infra-controller/blob/v2.4.0-ocp3/docs/manuals/network_isolation.md)
- [VPC Routing Profiles](https://github.com/rh-ecosystem-edge/infra-controller/blob/v2.4.0-ocp3/docs/manuals/vpc/vpc_routing_profiles.md)
- [BGP Peering](https://github.com/rh-ecosystem-edge/infra-controller/blob/v2.4.0-ocp3/docs/manuals/networking/bgp_peering.md)
