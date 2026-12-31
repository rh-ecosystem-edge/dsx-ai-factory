---
title: "Preparing site input for NICo deployment"
weight: 1
---

When you deploy NICo, start with the `site-core-definitions.yaml` example in
[Deploying site infrastructure](../../deployment/11-site-infra/#site-values).
Apply the BF3 lab settings below before generating the Helm values.

## Configure the site networks

Keep `dpuPolicy: manage`, set `domain` to the lab domain and use the agreed
`datacenterAsn` (example `65000`). Enable the complete `bmc` block,
including its reserved allocation policy. Replace the example prefixes
and gateways with the values approved for your lab.

| Network | Type | Prefix | Gateway | `reserveFirst` |
|---|---|---|---|---|
| `admin` | `admin` | `192.168.255.0/24` | `192.168.255.1` | 5 |
| `bmc` | `underlay` | `10.0.0.0/27` | `10.0.0.1` | 7 |

## Configure the address pools, Admin VPC and service VIPs

Replace the example `pools`, `fnn` and `metallb` sections in
`site-core-definitions.yaml` with the following lab values, substituting
the approved ranges and route targets.

```yaml
pools:
  loIP: {start: 192.168.200.1, end: 192.168.200.14}
  vpcDpuLo: {start: 192.168.200.15, end: 192.168.200.30}
  vni: {start: 100000, end: 199999}
  vpcVni: {start: 1, end: 100}
  externalVpcVni: {start: 300000, end: 399999}
  vlanId: {start: 100, end: 4094}
  fnnAsn: {start: 4200100000, end: 4200100254}

fnn:
  useVpcVrfLoopback: true
  adminVpc:
    enabled: true
    vpcVni: 200000
    routingProfile:
      internal: true
      routeTargetImports:
        - {asn: 65000, vni: 50100}

metallb:
  vipPool: 10.0.0.3-10.0.0.7
  vips:
    api: 10.0.0.3
    pxe: 10.0.0.4
    dns: 10.0.0.5
    dhcp: 10.0.0.6
    ntp: [10.0.0.7]
```
