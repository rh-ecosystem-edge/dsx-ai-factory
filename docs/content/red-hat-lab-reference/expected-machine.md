---
title: "Reserving management addresses for an Expected Machine"
weight: 2
---

When the [site configuration](../../deployment/11-site-infra/#site-values) uses
`allocationStrategy: reserved`, NICo needs a fixed reservation for each
interface before it can issue a lease. For a host with one managed DPU,
register the host BMC, DPU BMC, and DPU operating system's out-of-band
interface (`oob_net0`) together in one Expected Machine record.

## Prepare the reservations

After deploying NICo Core, [configure the admin CLI](../../operations/cli-tools/#nico-admin-cli)
and confirm that the management VLAN relays DHCP requests to the
`nico-dhcp` VIP. BMCs can request leases as soon as standby power is
available, even while the host is off.

Save the following array as `interfaces.json`. Replace the example MAC
addresses with the three device MACs. Choose unused addresses in the
`bmc` prefix outside the gateway, `reserveFirst` range, service VIPs,
and other static assignments. This example uses the lab's
[management subnet]({{< relref "/red-hat-lab-reference/#dedicated-management-subnet" >}}) (`10.0.0.0/27`) and sets
`network_segment_type` to `2` to require an underlay segment.

```json
[
  {
    "role": "host_bmc",
    "mac_address": "02:00:00:00:00:01",
    "ip_allocation": "fixed",
    "fixed_ip": "10.0.0.11",
    "network_segment_type": 2
  },
  {
    "role": "dpu_bmc",
    "mac_address": "02:00:00:00:00:02",
    "ip_allocation": "fixed",
    "fixed_ip": "10.0.0.12",
    "network_segment_type": 2
  },
  {
    "role": "dpu_os",
    "mac_address": "02:00:00:00:00:03",
    "ip_allocation": "fixed",
    "fixed_ip": "10.0.0.13",
    "network_segment_type": 2
  }
]
```

## Register and verify the host

For a new host, set `BMC_USERNAME`, `BMC_PASSWORD`, and `CHASSIS_SERIAL`
to the host BMC credentials and host chassis serial number. Run the
command in a protected shell because the password can appear in process
listings. Use `jq` to read the host BMC MAC from the same file so it
matches the `host_bmc` entry.

```bash
nico-admin-cli expected-machine add \
  --bmc-mac-address "$(jq -er '.[] | select(.role == "host_bmc") | .mac_address' interfaces.json)" \
  --bmc-username "${BMC_USERNAME:?}" \
  --bmc-password "${BMC_PASSWORD:?}" \
  --chassis-serial-number "${CHASSIS_SERIAL:?}" \
  --interfaces "$(cat interfaces.json)"

nico-admin-cli expected-machine show
```

Confirm that the host appears under its BMC MAC and chassis serial number.
Enable DHCP or renew the leases on all three interfaces and verify that
each receives its assigned address. If an interface receives no lease,
check its MAC, the DHCP relay, and the matching underlay prefix.
This step completes host registration for provisioning. Skip the
registration command in [Deploying RHEL](../../deployment/20-rhel/#step-1--register-the-node)
if you already registered the host here.
