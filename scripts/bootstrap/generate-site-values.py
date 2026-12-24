#!/usr/bin/env python3
"""Render a site's Helm values files from a flat site-input YAML."""

import argparse
from pathlib import Path
import sys

import yaml

from bootstrap_utils import progress, validate_schema


IP_RANGE = {"start": str, "end": str}
INT_RANGE = {"start": int, "end": int}
NETWORK_TYPES = ("admin", "underlay", "hostinband")
ROUTE_TARGET = {"asn": int, "vni": int}

SCHEMA = {
    "schemaVersion": int,
    "domain": str,
    "dpuPolicy": str,
    "fabricPrefixes": list,
    "networks": list,
    "pools": {
        "loIP": IP_RANGE,
        "vpcDpuLo": IP_RANGE,
        "secondaryVtepIp": IP_RANGE,
        "vni": INT_RANGE,
        "vpcVni": INT_RANGE,
        "externalVpcVni": INT_RANGE,
        "vlanId": INT_RANGE,
        "fnnAsn": INT_RANGE,
    },
    "fnn": dict,
    "networkSecurityGroup": {
        "statefulAclsEnabled": bool,
        "maxNetworkSecurityGroupSize": int,
    },
    "metallb": {
        "vipPool": str,
        "vips": {"api": str, "pxe": str, "dns": str, "dhcp": str, "ntp": list},
        "bgp": {"localASN": int, "peers": list},
        "nodeNetwork": {
            "interface": str, "type": str, "address": str, "prefixLength": int,
            "bond": {"mode": str, "members": list, "lacpRate": str, "miimon": int},
        },
    },
}

REQUIRED_POOLS = (
    "loIP", "vpcDpuLo", "secondaryVtepIp",
    "vni", "vpcVni", "externalVpcVni", "vlanId", "fnnAsn",
)


def validate_route_targets(path, route_targets):
    for index, route_target in enumerate(route_targets):
        if not isinstance(route_target, dict) or set(route_target) != {"asn", "vni"}:
            raise ValueError(f"{path}[{index}]: expected a mapping with exactly asn and vni")
        if not isinstance(route_target["asn"], int) or not isinstance(route_target["vni"], int):
            raise ValueError(f"{path}[{index}]: asn and vni must be integers")


def validate_networks(networks):
    if not networks:
        raise ValueError("networks: at least one network is required")
    names = set()
    has_admin = False
    for index, network in enumerate(networks):
        path = f"networks[{index}]"
        if not isinstance(network, dict):
            raise ValueError(f"{path}: expected a mapping")
        for field in ("name", "type", "prefix", "gateway"):
            if not isinstance(network.get(field), str) or not network[field].strip():
                raise ValueError(f"{path}.{field}: expected a non-empty string")
        if network["name"] in names:
            raise ValueError(f"{path}.name: duplicate network name {network['name']!r}")
        names.add(network["name"])
        if network["type"] not in NETWORK_TYPES:
            raise ValueError(f"{path}.type: must be one of {NETWORK_TYPES}")
        has_admin = has_admin or network["type"] == "admin"
        if "mtu" in network and not isinstance(network["mtu"], int):
            raise ValueError(f"{path}.mtu: expected an integer")
        if "reserveFirst" in network and not isinstance(network["reserveFirst"], int):
            raise ValueError(f"{path}.reserveFirst: expected an integer")
        if "allocationStrategy" in network and not isinstance(network["allocationStrategy"], str):
            raise ValueError(f"{path}.allocationStrategy: expected a string")
    if not has_admin:
        raise ValueError("networks: at least one network with type 'admin' is required")


def validate_fnn(fnn):
    if "useVpcVrfLoopback" in fnn and not isinstance(fnn["useVpcVrfLoopback"], bool):
        raise ValueError("fnn.useVpcVrfLoopback: expected a boolean")
    admin_vpc = fnn.get("adminVpc")
    if admin_vpc is not None:
        if not isinstance(admin_vpc, dict):
            raise ValueError("fnn.adminVpc: expected a mapping")
        if "enabled" in admin_vpc and not isinstance(admin_vpc["enabled"], bool):
            raise ValueError("fnn.adminVpc.enabled: expected a boolean")
        if "vpcVni" in admin_vpc and not isinstance(admin_vpc["vpcVni"], int):
            raise ValueError("fnn.adminVpc.vpcVni: expected an integer")
        profile = admin_vpc.get("routingProfile")
        if profile is not None:
            if "internal" in profile and not isinstance(profile["internal"], bool):
                raise ValueError("fnn.adminVpc.routingProfile.internal: expected a boolean")
            validate_route_targets(
                "fnn.adminVpc.routingProfile.routeTargetImports",
                profile.get("routeTargetImports") or [],
            )
    for name, profile in (fnn.get("routingProfiles") or {}).items():
        if not name.isupper():
            raise ValueError(f"fnn.routingProfiles.{name}: profile name must be UPPERCASE")
        if not isinstance(profile, dict):
            raise ValueError(f"fnn.routingProfiles.{name}: expected a mapping")
        if "internal" in profile and not isinstance(profile["internal"], bool):
            raise ValueError(f"fnn.routingProfiles.{name}.internal: expected a boolean")
        validate_route_targets(
            f"fnn.routingProfiles.{name}.routeTargetImports", profile.get("routeTargetImports") or [],
        )
        validate_route_targets(
            f"fnn.routingProfiles.{name}.routeTargetsOnExports", profile.get("routeTargetsOnExports") or [],
        )


def validate_bgp_peers(peers):
    if not peers:
        raise ValueError("metallb.bgp.peers: required field is missing or empty")
    for peer in peers:
        if not isinstance(peer, dict):
            raise ValueError("metallb.bgp.peers: expected a list of mappings")
        if not isinstance(peer.get("peerASN"), int):
            raise ValueError("metallb.bgp.peers[].peerASN: required integer field is missing")
        if not isinstance(peer.get("peerAddress"), str) or not peer["peerAddress"].strip():
            raise ValueError("metallb.bgp.peers[].peerAddress: required field is missing")
        if "peerPort" in peer and not isinstance(peer["peerPort"], int):
            raise ValueError("metallb.bgp.peers[].peerPort: expected an integer")
        if "name" in peer and (not isinstance(peer["name"], str) or not peer["name"].strip()):
            raise ValueError("metallb.bgp.peers[].name: expected a non-empty string")


def validate_node_network(node_network):
    if not node_network:
        return
    node_type = node_network.get("type", "ethernet")
    if node_type not in ("ethernet", "bond"):
        raise ValueError("metallb.nodeNetwork.type: must be 'ethernet' or 'bond'")
    if node_type == "bond" and not (node_network.get("bond") or {}).get("members"):
        raise ValueError("metallb.nodeNetwork.bond.members: required when type is 'bond'")


def validate_settings(config):
    """Validate the site-input YAML's shape, then the fields this script requires to render."""
    validate_schema(config, SCHEMA)
    if "domain" not in config:
        raise ValueError("domain: required field is missing")
    if config.get("dpuPolicy", "ignore") not in ("manage", "ignore"):
        raise ValueError("dpuPolicy: must be 'manage' or 'ignore'")
    for prefix in config.get("fabricPrefixes") or []:
        if not isinstance(prefix, str) or not prefix.strip():
            raise ValueError("fabricPrefixes: expected a list of non-empty strings")
    validate_networks(config.get("networks") or [])
    pools = config.get("pools") or {}
    for pool in REQUIRED_POOLS:
        if "start" not in (pools.get(pool) or {}):
            raise ValueError(f"pools.{pool}: required field is missing")
    if "fnn" in config:
        validate_fnn(config["fnn"])
    metallb = config.get("metallb") or {}
    if "vipPool" not in metallb:
        raise ValueError("metallb.vipPool: required field is missing")
    bgp = metallb.get("bgp") or {}
    if "localASN" not in bgp:
        raise ValueError("metallb.bgp.localASN: required field is missing")
    validate_bgp_peers(bgp.get("peers") or [])
    validate_node_network(metallb.get("nodeNetwork") or {})
    for ip in (metallb.get("vips") or {}).get("ntp") or []:
        if not isinstance(ip, str) or not ip.strip():
            raise ValueError("metallb.vips.ntp: expected a list of non-empty strings")


def render_route_targets(route_targets):
    entries = ", ".join(f"{{ asn = {rt['asn']}, vni = {rt['vni']} }}" for rt in route_targets)
    return f"[ {entries} ]"


def render_nico_core(config):
    dpu_policy = config.get("dpuPolicy", "ignore")
    pools = config["pools"]

    toml_lines = []
    fabric_prefixes = config.get("fabricPrefixes") or []
    if fabric_prefixes:
        joined = ", ".join(f'"{prefix}"' for prefix in fabric_prefixes)
        toml_lines.append(f"site_fabric_prefixes = [{joined}]")

    toml_lines += [
        f'initial_domain_name = "{config["domain"]}"',
        "attestation_enabled = false",
        "tpm_required = false",
        "",
        "[site_explorer]",
        'run_interval = "30s"',
        f'dpu_policy = "{dpu_policy}"',
    ]
    if dpu_policy == "ignore":
        toml_lines.append("allow_zero_dpu_hosts = true")

    for network in config["networks"]:
        toml_lines += [
            "",
            f'[networks.{network["name"]}]',
            f'type = "{network["type"]}"',
            f'prefix = "{network["prefix"]}"',
            f'gateway = "{network["gateway"]}"',
            f'mtu = {network.get("mtu", 1500)}',
            f'reserve_first = {network.get("reserveFirst", 0)}',
        ]
        if network.get("allocationStrategy"):
            toml_lines.append(f'allocation_strategy = "{network["allocationStrategy"]}"')

    ip_pools = (
        ("loIP", "lo-ip"), ("vpcDpuLo", "vpc-dpu-lo"), ("secondaryVtepIp", "secondary-vtep-ip"),
    )
    for key, name in ip_pools:
        pool = pools[key]
        toml_lines += [
            "",
            f"[pools.{name}]",
            'type = "ipv4"',
            f'ranges = [{{ start = "{pool["start"]}", end = "{pool["end"]}" }}]',
        ]

    int_pools = (
        ("vni", "vni"), ("vpcVni", "vpc-vni"), ("externalVpcVni", "external-vpc-vni"),
        ("vlanId", "vlan-id"), ("fnnAsn", "fnn-asn"),
    )
    for key, name in int_pools:
        pool = pools[key]
        toml_lines += [
            "",
            f"[pools.{name}]",
            'type = "integer"',
            f'ranges = [{{ start = "{pool["start"]}", end = "{pool["end"]}" }}]',
        ]

    fnn = config.get("fnn")
    if fnn:
        toml_lines += ["", "[fnn]"]
        if "useVpcVrfLoopback" in fnn:
            toml_lines.append(f'use_vpc_vrf_loopback = {str(fnn["useVpcVrfLoopback"]).lower()}')

        admin_vpc = fnn.get("adminVpc")
        if admin_vpc:
            toml_lines += ["", "[fnn.admin_vpc]"]
            if "enabled" in admin_vpc:
                toml_lines.append(f'enabled = {str(admin_vpc["enabled"]).lower()}')
            if "vpcVni" in admin_vpc:
                toml_lines.append(f'vpc_vni = {admin_vpc["vpcVni"]}')
            profile = admin_vpc.get("routingProfile")
            if profile:
                toml_lines += ["", "[fnn.admin_vpc.routing_profile]"]
                if "internal" in profile:
                    toml_lines.append(f'internal = {str(profile["internal"]).lower()}')
                if profile.get("routeTargetImports"):
                    toml_lines.append(
                        f'route_target_imports = {render_route_targets(profile["routeTargetImports"])}',
                    )

        for name, profile in (fnn.get("routingProfiles") or {}).items():
            toml_lines += ["", f"[fnn.routing_profiles.{name}]"]
            if "internal" in profile:
                toml_lines.append(f'internal = {str(profile["internal"]).lower()}')
            if profile.get("routeTargetImports"):
                toml_lines.append(
                    f'route_target_imports = {render_route_targets(profile["routeTargetImports"])}',
                )
            if profile.get("routeTargetsOnExports"):
                toml_lines.append(
                    f'route_targets_on_exports = {render_route_targets(profile["routeTargetsOnExports"])}',
                )

    nsg = config.get("networkSecurityGroup")
    if nsg:
        toml_lines += ["", "[network_security_group]"]
        if "statefulAclsEnabled" in nsg:
            toml_lines.append(f'stateful_acls_enabled = {str(nsg["statefulAclsEnabled"]).lower()}')
        if "maxNetworkSecurityGroupSize" in nsg:
            toml_lines.append(f'max_network_security_group_size = {nsg["maxNetworkSecurityGroupSize"]}')

    toml_lines.append("")
    values = {
        "nico-api": {
            "siteConfig": {
                "enabled": True,
                "nicoApiSiteConfig": "\n".join(toml_lines),
            },
        },
    }

    vips = (config.get("metallb") or {}).get("vips") or {}

    if "api" in vips:
        api_vip = vips["api"]
        values["nico-api"]["externalService"] = {
            "enabled": True,
            "annotations": {"metallb.universe.tf/loadBalancerIPs": api_vip},
        }
        values["nico-api"]["certificate"] = {"ipAddresses": [api_vip]}

    if "pxe" in vips:
        values["nico-pxe"] = {
            "externalService": {
                "enabled": True,
                "annotations": {
                    "metallb.universe.tf/loadBalancerIPs": vips["pxe"],
                    "metallb.universe.tf/allow-shared-ip": "nico-pxe-vip",
                },
            },
        }

    if "dns" in vips:
        values.setdefault("unbound", {})["externalService"] = {
            "enabled": True,
            "annotations": {
                "metallb.universe.tf/loadBalancerIPs": vips["dns"],
                "metallb.universe.tf/allow-shared-ip": "nico-dns-vip",
            },
        }

    if "ntp" in vips:
        values["nico-ntp"] = {
            "enabled": True,
            "externalService": {
                "enabled": True,
                "perPodAnnotations": [
                    {"metallb.universe.tf/loadBalancerIPs": ip} for ip in vips["ntp"]
                ],
            },
        }

    if "dhcp" in vips:
        values["nico-dhcp"] = {
            "externalService": {
                "enabled": True,
                "annotations": {"metallb.universe.tf/loadBalancerIPs": vips["dhcp"]},
            },
        }
        hook_parameters = {}
        if "dns" in vips:
            hook_parameters["nameservers"] = vips["dns"]
        if "pxe" in vips:
            hook_parameters["provisioningServer"] = vips["pxe"]
        if "ntp" in vips:
            hook_parameters["ntpServer"] = ",".join(vips["ntp"])
        if hook_parameters:
            values["nico-dhcp"]["config"] = {"kea": {"hookParameters": hook_parameters}}

    # unbound serves A records for the .forge/.nico hostnames DPU/host agents
    # resolve directly (crates/agent, crates/pxe): carbide-api.forge, carbide-pxe.forge,
    # carbide-ntp.forge. Built from whichever VIPs above are present.
    local_data = []
    if "api" in vips:
        local_data.append({"name": "nico-api.nico", "addresses": [vips["api"]]})
        local_data.append({"name": "carbide-api.forge", "addresses": [vips["api"]]})
    if "pxe" in vips:
        local_data.append({"name": "carbide-pxe.forge", "addresses": [vips["pxe"]]})
    if "ntp" in vips:
        local_data.append({"name": "carbide-ntp.forge", "addresses": vips["ntp"]})
    if local_data:
        values.setdefault("unbound", {})["localData"] = local_data

    return values


def render_infra_site(config):
    metallb = config["metallb"]
    bgp = metallb["bgp"]
    node_network = metallb.get("nodeNetwork") or {}

    return {
        "metallb": {
            "mode": "bgp",
            "addressPools": [
                {"name": "site-vips", "addresses": [metallb["vipPool"]], "autoAssign": False},
            ],
            "bgp": {
                "localASN": bgp["localASN"],
                "peers": [
                    {
                        "name": peer.get("name") or f"tor-{i + 1}",
                        "peerASN": peer["peerASN"],
                        "peerAddress": peer["peerAddress"],
                        "peerPort": peer.get("peerPort", 179),
                    }
                    for i, peer in enumerate(bgp["peers"])
                ],
                "advertisement": {"aggregationLength": 32, "communities": [], "localPref": 0},
            },
        },
        "nodeNetwork": {
            "enabled": bool(node_network),
            "interface": node_network.get("interface", ""),
            "type": node_network.get("type", "ethernet"),
            "address": node_network.get("address", ""),
            "prefixLength": node_network.get("prefixLength", 24),
            "bond": {
                "mode": (node_network.get("bond") or {}).get("mode", "802.3ad"),
                "members": (node_network.get("bond") or {}).get("members", []),
                "lacpRate": (node_network.get("bond") or {}).get("lacpRate", "fast"),
                "miimon": (node_network.get("bond") or {}).get("miimon", 100),
            },
        },
    }


def literal_block_str(dumper, data):
    style = "|" if "\n" in data else None
    return dumper.represent_scalar("tag:yaml.org,2002:str", data, style=style)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--in", dest="input", required=True, type=Path, help="Path to the site-input YAML")
    parser.add_argument("--out", required=True, type=Path, help="Directory to write the generated values files into")
    args = parser.parse_args()

    with progress(f"Reading site input from {args.input}"):
        try:
            with args.input.open(encoding="utf-8") as input_file:
                config = yaml.safe_load(input_file)
        except OSError as error:
            parser.error(str(error))
        except yaml.YAMLError:
            parser.error(f"{args.input}: invalid YAML")

    with progress("Validating site input"):
        try:
            validate_settings(config)
        except ValueError as error:
            parser.error(f"{args.input}: {error}")

    with progress("Preparing output directory"):
        args.out.mkdir(parents=True, exist_ok=True)
        yaml.add_representer(str, literal_block_str)

    nico_core_path = args.out / "nico-core-generated.yaml"
    with progress(f"Writing {nico_core_path}"):
        with nico_core_path.open("w", encoding="utf-8") as output_file:
            yaml.dump(render_nico_core(config), output_file, default_flow_style=False, sort_keys=False)

    infra_site_path = args.out / "infra-site-generated.yaml"
    with progress(f"Writing {infra_site_path}"):
        with infra_site_path.open("w", encoding="utf-8") as output_file:
            yaml.dump(render_infra_site(config), output_file, default_flow_style=False, sort_keys=False)

    return 0


if __name__ == "__main__":
    sys.exit(main())
