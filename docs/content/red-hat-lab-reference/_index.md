---
title: "Red Hat Lab Reference"
weight: 7
layout: single
description: "BlueField-3 managed DPU topology, EVPN/VXLAN addressing, and provisioning checks"
---

This lab uses one OpenShift management node running NICo and one target
host with a BlueField-3 (BF3) DPU. NICo manages the DPU, which provides
EVPN/VXLAN connectivity for the host.

## Goal and assumptions

- One management OpenShift node runs NICo.
- One target host contains a BlueField-3 DPU.
- The host boots through the DPU host-facing PF.
- NICo manages the DPU (`dpu_policy: manage`).
- The DPU answers DHCP locally on the host-facing PF.
- PXE, DNS, NTP, and NICo API traffic crosses the DPU Admin VXLAN overlay.
- The management node keeps its existing single primary NIC.
- NICo service VIPs are advertised with MetalLB L2 on the Dedicated
  management subnet.
- The fabric provides a routed path between the Admin overlay and the NICo
  service-VIP subnet.
- BGP/EVPN/VXLAN run only on the DPU data-plane side. No management-plane BGP
  is configured on the OpenShift primary NIC.
- The target host, BF3 firmware/operating mode, and physical cabling are
  prepared before this lab design is applied.

## Physical topology

![Switch A extends the management VLAN to Switch B, which relays DHCP to NICo and routes Admin traffic from the BF3.](BF3-MANAGED-DPU-EVPN-LAB.svg)

Keep the existing cabling. Reassign the SNO port on Switch B to the
dedicated management VLAN and extend that VLAN to Switch A. Switch B
routes Admin traffic to the NICo VIPs locally. The inter-switch trunk
carries management VLAN traffic only for this design.

**Confirm before migration** that Switch B supports L3 VNI termination,
inter-VRF routing, and DHCP relay to a server VIP on the client subnet.
If same-subnet relay is unsupported, arrange a separately routed DHCP
endpoint with the network team before moving the BMCs. MetalLB L2
advertisement alone cannot deliver client broadcasts to the DHCP service.

## Requested lab IP addresses

Request four non-overlapping CIDRs and a dedicated management VLAN ID.
All new addresses below are examples pending lab approval. Check for
overlap with the lab fabric and OpenShift machine, pod, and service networks.

| Request | Example | Purpose |
|---|---|---|
| Dedicated management VLAN | `10.0.0.0/27` | Switch B SVI, SNO, five VIPs and three management clients |
| DPU transport pool | `192.168.200.0/27` | Two disjoint loopback ranges advertised over the routed fabric |
| Admin overlay | `192.168.255.0/24` | NICo assigns the host an Admin address before tenant allocation |
| Tenant overlay | `192.168.254.0/24` | Create the tenant segment through the NICo API when provisioning the tenant VPC |

Keep the Admin and management prefixes separate. They occupy different
Layer 2 domains. The tenant VPC must not inherit the Admin route to
management services.

### Dedicated management subnet

The Dev Preview uses one NTP replica. The lab needs **10 of 30 usable
addresses** in the /27, leaving 20 for future use.

| Purpose | Example address | Assignment |
|---|---|---|
| Management gateway and DHCP relay | `10.0.0.1` | Switch B SVI |
| OpenShift SNO primary NIC | `10.0.0.2` | Configure during the fresh SNO install |
| NICo API | `10.0.0.3` | MetalLB VIP |
| NICo PXE | `10.0.0.4` | MetalLB VIP |
| NICo DNS (Unbound) | `10.0.0.5` | MetalLB VIP |
| NICo DHCP | `10.0.0.6` | MetalLB VIP and Switch B relay destination |
| NICo NTP | `10.0.0.7` | MetalLB VIP |
| Host BMC | `10.0.0.11` | Fixed DHCP reservation for `host_bmc` |
| BF3 BMC | `10.0.0.12` | Fixed DHCP reservation for `dpu_bmc` |
| BF3 OOB | `10.0.0.13` | Fixed DHCP reservation for `dpu_os` |

Limit MetalLB to the five VIPs. Exclude the SVI, node and VIP addresses
from DHCP allocation. Do not run another DHCP server on this VLAN.

### DPU transport and overlay addressing

| Resource | Example | Allocation |
|---|---|---|
| `loIP` | `192.168.200.1–192.168.200.14` | One loopback and underlay VTEP per DPU |
| `vpcDpuLo` | `192.168.200.15–192.168.200.30` | One EVPN next hop per VPC/DPU pair, including Admin and tenant |
| Admin gateway | `192.168.255.1` | Configure in the NICo Admin segment |
| Tenant gateway | `192.168.254.1` | Configure with the tenant segment |

The transport CIDR supplies loopback addresses. The unnumbered `p0`
link uses IPv6 link-local peering and needs no IPv4 gateway from this pool.

### ASN and EVPN/VNI pool definitions

Coordinate the ASN and VNI ranges with the fabric team before deployment.

| Purpose | Example range | Notes |
|---|---|---|
| FNN ASN pool | `4200100000-4200100254` | Must not overlap fabric ASNs. |
| VNI pools | `100000-199999`, `300000-399999` | Must be unique in the lab fabric. |

Reserve Admin VNI `200000` separately and coordinate the internal VPC
VNI range `1–100` with the fabric team. The examples below use datacenter
ASN `65000` and service route target `65000:50100`.

## Collect the management inventory

Record the following values in your site's inventory before moving the
management interfaces to the new VLAN. The reference host is a Dell
PowerEdge R750 with a BlueField-3 DPU.

| Device | Values to collect | Redfish resource or interface |
|---|---|---|
| Host | Chassis serial number and SKU | `/redfish/v1/Systems/System.Embedded.1` |
| Host BMC | iDRAC MAC and current IP address | `/redfish/v1/Managers/iDRAC.Embedded.1/EthernetInterfaces/NIC.1` |
| BF3 | Card serial number and part number | `/redfish/v1/Chassis/Card1` |
| BF3 BMC | BMC MAC and current IP address | `/redfish/v1/Managers/Bluefield_BMC/EthernetInterfaces/eth0` |
| BF3 OOB | DPU operating system MAC address | `oob_net0` |

Obtain the BMC credentials from your site's credential store. Keep the
old management addresses available until you verify the new leases.

## Connection 1 — NICo to BMC and DPU OOB

Permit TCP 443 from NICo to both BMCs for Redfish discovery, firmware
and lifecycle operations. Obtain the MAC of `oob_net0` separately from
the BF3 BMC MAC before registration.

BMCs can request DHCP leases on standby power. Reserve all three management
addresses before moving the devices to the VLAN or renewing their leases.

## Connection 2 — BMC/OOB to NICo VIPs

1. The host BMC, BF3 BMC and BF3 OOB send DHCP broadcasts on the management
   VLAN (UDP 68 to 67). Switch A forwards them over the trunk.
2. Switch B relays them to the `nico-dhcp` VIP on UDP 67, setting `giaddr`
   to the management SVI address. Central NICo DHCP requires a relayed
   request and uses the relay address to select the underlay segment.
3. The relay returns the DHCP replies to the clients. Verify all three
   addresses against the Expected Machine reservations.

Allow the BF3 OOB interface to reach the API VIP over gRPC/TLS on TCP 443,
PXE over HTTP(S) on TCP 80/443 as configured, DNS on UDP/TCP 53 and NTP
on UDP 123. Confirm whether the boot chain also requires TFTP (UDP 69).
The API Service forwards external TCP 443 to the internal gRPC port 1079.

## Connection 3 — target host to NICo VIPs through the DPU

The BF3 answers host DHCP locally on the host-facing PF. The management
relay handles only the BMC/OOB clients. Once the host has an Admin
address, its traffic follows this path.

```text
Target host → BF3 host-facing PF → Admin VXLAN over p0
  → Switch B Admin VRF → management SVI → MetalLB VIP on SNO
```

Configure both directions on Switch B.

1. Terminate the Admin L3 VNI and advertise the allowed service routes
   into EVPN with the service route target (example `65000:50100`).
   The NICo Admin routing profile imports this target.
2. Import the Admin host routes with the native Admin route target
   (example `65000:200000`) into the management routing domain. Verify
   that the DPU next hops resolve through the underlay and the SNO node
   returns Admin traffic through Switch B.
3. Permit the host to reach the API, PXE, DNS and NTP VIPs on the ports
   listed above and allow return traffic. Block access to the BMCs, OOB
   interface and unrelated management endpoints. The host does not need
   DHCP forwarding across this boundary.

## Connection 4 — DPU p0 to EVPN fabric

Configure the BF3 `p0` uplink as a routed DPU/ToR port, not an L2 access port.

On Switch B:

- Use a routed layer-3 port facing BF3 `p0`.
- Do not configure LACP on `p0`.
- Enable IPv6 link-local addressing and router advertisements.
- Accept eBGP unnumbered peering from the DPU.
- Enable IPv4 unicast and L2VPN EVPN address families on that session.
- Accept the DPU ASN from the configured ASN pool.
- Filter announcements to the agreed loopback, VTEP, Admin, and service
  prefixes.
- Support VXLAN/VTEP forwarding.
- Configure MTU at least 1600 bytes end to end; 9000 is preferred if every
  hop supports it.

## Validation sequence

1. **Fabric and SNO** — Verify the VLAN trunk, Switch B SVI, SNO gateway
   and access to required OpenShift services. Confirm the five MetalLB
   Services have the requested addresses and the NTP StatefulSet has one replica.
2. **Management DHCP** — Check the Expected Machine record, then renew all
   three leases. Verify the relay sets `giaddr` to the SVI and all three
   clients receive their fixed addresses. Test Redfish from NICo to both BMCs
   and gRPC/TLS from OOB to the API VIP on TCP 443.
3. **DPU underlay** — Verify unnumbered eBGP, IPv4 unicast and L2VPN EVPN
   on `p0`. Check reachability of the loopback and per-VPC next hops.
4. **Admin overlay** — Confirm NICo creates the Admin VPC, the DPU imports
   the service routes and Switch B installs the Admin return routes.
   Check the host receives local DHCP from the BF3.
5. **Provisioning** — Boot through the host-facing PF. Verify the iPXE URL,
   DNS, NTP and API endpoints use the intended VIPs. Check that the Admin
   host cannot reach BMC management services.

## Common failure modes

- **No management leases** — Check trunk membership, same-subnet relay
  support, nonzero `giaddr`, the underlay prefix and all three fixed reservations.
- **No EVPN session** — Check that `p0` is routed, IPv6 link-local peering
  is enabled and the fabric accepts the DPU ASN.
- **Local host DHCP succeeds but PXE fails** — Verify service route imports,
  Admin return routes, ACLs and VXLAN MTU on Switch B.
- **VIP conflicts** — Check that the MetalLB pool excludes the SVI, node
  and management client reservations.

## Reference design

This lab uses the upstream single-uplink management-node option together with
a managed target DPU. The management node's primary NIC carries management,
OpenShift node, and NICo service traffic. The BF3 target DPU remains the
EVPN/VXLAN data-plane endpoint.

See the upstream [site controller networking topology](https://github.com/rh-ecosystem-edge/infra-controller/blob/v2.4.0-ocp3/docs/getting-started/prerequisites/network.md#site-controller-networking-topology).

## Next steps

1. [Preparing site input for NICo deployment](./site-input/) — Apply the lab
   settings to `site-core-definitions.yaml` before generating Helm values.
2. [Reserving management addresses for an Expected Machine](./expected-machine/) —
   Once NICo Core is available, register the host BMC, BF3 BMC and BF3 OOB
   interface together on the host record.
