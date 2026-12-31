---
title: "Deploying site infrastructure"
weight: 11
---

This is the **site tier**: the controller that runs next to the hardware.
Where the cloud tier is the shared central API, the site tier is what
actually talks to the machines in one datacenter. Everything on this page
runs in the `nico-system` namespace and lays down what NICo Core needs
before it can start: this site's network definition, Vault as the
site's secrets store and certificate authority, NATS, and the site's
PostgreSQL cluster.

> **Vault starts sealed, and this is expected.** Once installed, the Vault
> pod is `Running` but sealed — the infrastructure is in place, but the
> init and unseal ceremony hasn't happened yet. Don't deploy NICo Core
> until Vault is initialized and unsealed: Core requests certificates from
> Vault at startup and will crash-loop if Vault is absent or sealed.

## Site values

Before installing anything, describe this site as data: its networks,
IP/VNI pools, and MetalLB L2 VIPs, in a single input file. Edit every value
marked `EDIT` for your site — domain, the `admin` network (required even as
a dummy prefix if you have no real admin network), optional `bmc`/`inband`
networks, the resource pools, and the MetalLB VIP pool.

The optional `bmc` example uses `allocationStrategy: reserved` so only
interfaces with fixed reservations receive DHCP leases. Omitting the setting
allows dynamic allocation. Configure DHCP relay on the BMC/OOB VLAN to
forward requests to the `nico-dhcp` VIP. After deploying NICo Core,
[register the management interfaces](../../red-hat-lab-reference/expected-machine/) before
they request their first leases.

If `dpuPolicy` is `manage` and a host boots through its DPU, enable the FNN
Admin VPC. The fabric must also accept the DPU's `p0` BGP/EVPN session and
provide a routed path between the Admin overlay and the NICo service VIP
subnet. MetalLB L2 advertisement serves management-subnet clients, including
DPU OOB; it does not by itself make the VIPs reachable from the Admin overlay.

Save this file as `site-core-definitions.yaml`:

```yaml {title="site-core-definitions.yaml"}
# Edit every value below for your site before continuing.
schemaVersion: 1

domain: nico.local                 # EDIT: this site's DNS domain
dpuPolicy: manage                  # EDIT: "manage" if this site will ever use DPUs — it's
                                    # just a default for hosts added later, safe to set before
                                    # any DPU is attached. "ignore" only for sites that never will.
datacenterAsn: 65000               # EDIT: fabric-wide ASN forming native route-targets
                                    # (<datacenterAsn>:<vni>); must match the fabric
# fabricPrefixes:                  # EDIT: uncomment for FNN — tenant VPC prefixes only,
#   - 203.0.113.0/24               # never the admin or underlay networks below
#   - 198.51.100.0/24

networks:
  - name: admin                    # EDIT: required; at least one type: admin network
    type: admin
    # Use the full VLAN prefix; reserveFirst can carve out static space.
    prefix: 192.168.255.0/24       # EDIT: real prefix for DPU-backed boot; dummy only without DPUs
    gateway: 192.168.255.1
  # - name: bmc                    # EDIT: uncomment if you have BMC/iDRAC hardware
  #   type: underlay
  #   prefix: 10.0.0.0/24
  #   gateway: 10.0.0.254
  #   reserveFirst: 5
  #   allocationStrategy: reserved
  # - name: inband                 # EDIT: uncomment for zero-DPU host in-band networking
  #   type: hostinband
  #   prefix: 10.0.1.0/24
  #   gateway: 10.0.1.254
  #   reserveFirst: 5
  #   allocationStrategy: reserved

# Verify ASN, VNI, and loopback ranges aren't already used on your fabric.
pools:
  loIP: {start: 192.168.200.100, end: 192.168.200.150}        # EDIT: loopback IP pool
  vpcDpuLo: {start: 10.101.0.1, end: 10.101.0.254}            # EDIT: DPU loopback pool
  vni: {start: 100000, end: 199999}                           # EDIT: VNI range
  vpcVni: {start: 0, end: 100}                                # EDIT: VPC VNI range
  externalVpcVni: {start: 300000, end: 399999}                # EDIT: external VPC VNI range
  vlanId: {start: 100, end: 4094}                             # EDIT: VLAN ID range
  fnnAsn: {start: 4200100000, end: 4200100254}                # EDIT: fabric ASN range

fnn:                               # Required for DPU-backed Admin boot when dpuPolicy is manage.
  useVpcVrfLoopback: true
  adminVpc:
    enabled: true
    vpcVni: 200000                 # EDIT: fixed Admin VNI outside vpcVni and externalVpcVni
    routingProfile:
      internal: true
      # Conventional site-controller VIP route-target; replace with the
      # route-target your fabric actually exports for the service VIP subnet.
      routeTargetImports:
        - {asn: 65000, vni: 50100}
  # routingProfiles:               # EDIT: uncomment for tenant VPC routing profiles
  #   EXTERNAL:                    # Profile names must be UPPERCASE.
  #     internal: true
  #     routeTargetImports: [{asn: 65000, vni: 50100}]
  #     routeTargetsOnExports: [{asn: 65000, vni: 50500}]

# networkSecurityGroup:             # EDIT: uncomment to enable stateful NSGs (needs HBN >= 2.3 on every DPU)
#   statefulAclsEnabled: true
#   maxNetworkSecurityGroupSize: 200

metallb:
  vipPool: 192.168.100.0/28        # EDIT: this site's VIP range
  # Exposes nico-api/nico-pxe/unbound/nico-dhcp/nico-ntp on the provisioning
  # network, each on its own address from vipPool, and wires the hostnames DPU
  # and host agents resolve directly (carbide-api.forge, carbide-pxe.forge,
  # carbide-ntp.forge) into unbound. All keys are independent and optional —
  # delete any you don't need, or comment out the whole vips block to skip
  # external exposure entirely.
  # Bare metal only: on a cloud-backed cluster (e.g. ROSA), the cloud provider's
  # own LoadBalancer controller competes with MetalLB for these Services and VIPs
  # won't allocate reliably. Remove the vips block there.
  vips:
    api: 192.168.100.5             # EDIT: used as the API's TLS SAN
    pxe: 192.168.100.6             # EDIT: used as nico-dhcp's provisioningServer
    dns: 192.168.100.7             # EDIT: used as nico-dhcp's nameservers
    dhcp: 192.168.100.8            # EDIT
    ntp: [192.168.100.9]           # EDIT: one VIP per nico-ntp replica (1 in Dev Preview)
```

Render that file into the per-site Helm values the rest of this page
consumes. This runs the same pinned bootstrap image the suspended Jobs
below use, so the generator's behavior always matches what the cluster
will run:

```bash
# Render the per-site Helm values from site-core-definitions.yaml. Uses the
# same pinned image as the bootstrap Jobs (see bootstrap.image in
# charts/site-infra/values.yaml).
mkdir -p charts/values/generated

podman run --rm --user "$(id -u):$(id -g)" \
  -v "$PWD/site-core-definitions.yaml:/in/site-core-definitions.yaml:ro,Z" \
  -v "$PWD/charts/values/generated:/out:Z" \
  ghcr.io/rh-ecosystem-edge/dsx-ai-factory/nico-bootstrap:latest \
  generate-site-values.py --in /in/site-core-definitions.yaml --out /out
```

## Site infrastructure

Install Vault, NATS, and the site's Crunchy PostgreSQL cluster, along with
TLS certificates and four Jobs created **suspended**: Vault configuration,
the SSH console host key, site registration, and site-agent verification.
Each is unsuspended in its own step later, once its prerequisites exist.
The Vault configuration here runs single-instance with file storage
(`standalone`), not the Raft HA mode used elsewhere — sized for a single
site, not a shared multi-tenant cluster.

```bash
# Installs Vault, NATS, and the site’s Crunchy PostgreSQL cluster, along # with TLS certificates and the four suspended site bootstrap Jobs.

HELM_NO_PLUGINS=1 helm upgrade --install nico-site-infra ./charts/site-infra \
  --namespace nico-system \
  --create-namespace \
  --timeout 15m \
  -f charts/values/infra-site-defaults.yaml \
  -f charts/values/generated/infra-site-generated.yaml \
  --set-string bootstrap.config.registration.cloud.credentialSecretRef.name=nico-site-registration-client \
  --set-string bootstrap.config.registration.cloud.credentialSecretRef.namespace=nico-system \
  --set-string bootstrap.config.registration.cloud.credentialSecretRef.clientSecretKey=client-secret \
  --set-file bootstrap.siteScript=scripts/bootstrap/site-bootstrap.py \
  --set-file bootstrap.siteUtils=scripts/bootstrap/bootstrap_utils.py \
  --set vault.server.ha.enabled=false \
  --set vault.server.ha.raft.enabled=false \
  --set vault.server.standalone.enabled=true \
--set-json "vault.server.standalone.config=$(printf '%s' 'listener "tcp" {
  address = "[::]:8200"
  tls_cert_file = "/vault/userconfig/vault-tls/tls.crt"
  tls_key_file = "/vault/userconfig/vault-tls/tls.key"
  tls_client_ca_file = "/vault/userconfig/vault-tls/ca.crt"
}
storage "file" {
  path = "/vault/data"
}
disable_mlock = true
' | jq -Rs .)"
```

Wait for the Vault pod to come up before continuing — it will be
`Running` but still sealed:

```bash
oc -n nico-system wait --for=condition=Ready pod/vault-0 --timeout=150s
```

## Vault initialization and unseal

A fresh Vault is empty and sealed; it can't serve secrets or issue
certificates until this one-time ceremony runs. This generates a single
unseal key and root token (`-key-shares=1 -key-threshold=1`, appropriate
for a single-site standalone Vault), unseals Vault with that key,
confirms Vault is initialized/unsealed/using file storage, and stores the
root token in a Secret so the next step's Job can authenticate.

> [!IMPORTANT]
> Protect `vault_init_file`. It contains the Vault unseal key and initial root
> token. Keep it in secure, access-controlled storage and out of Git and logs.

```bash
umask 077
vault_init_dir=$(mktemp -d /private/tmp/nico-vault-init.XXXXXX)
vault_init_file="$vault_init_dir/vault-init.json"

# Initialize Vault and save the recovery material locally.
oc -n nico-system exec vault-0 -c vault -- \
  env VAULT_ADDR=https://vault.nico-system.svc:8200 \
  vault operator init -key-shares=1 -key-threshold=1 -format=json > "$vault_init_file"

jq -e '.unseal_keys_b64[0] and .root_token' "$vault_init_file" >/dev/null

# Send the unseal key to Vault through stdin.
jq -c '{key: .unseal_keys_b64[0]}' "$vault_init_file" |
  oc -n nico-system exec -i vault-0 -c vault -- \
    env VAULT_ADDR=https://vault.nico-system.svc:8200 \
    vault write -format=json sys/unseal - >/dev/null

# Verify that Vault is initialized, unsealed, and using file storage.
oc -n nico-system exec vault-0 -c vault -- \
  env VAULT_ADDR=https://vault.nico-system.svc:8200 \
  vault status -format=json |
  jq -e '{initialized,sealed,storage_type} | select(.initialized and (.sealed | not) and .storage_type == "file")'

# Create the Secret that supplies the bootstrap Job with its Vault token.
jq '{
  apiVersion: "v1",
  kind: "Secret",
  metadata: {name: "vault-unseal-secret", namespace: "nico-system"},
  stringData: {"root-token": .root_token}
}' "$vault_init_file" | oc create -f -
```

## Vault configuration

Unsuspend the Job that turns the now-unsealed Vault into the site's
certificate authority: it sets up Vault's secret stores, authentication,
and access policies, then blocks until the Vault-backed certificate
issuer NICo Core depends on is actually `Ready`.

```bash
# This Job configures Vault’s secret stores, authentication, and access policies, then waits for the Vault-backed certificate issuer to become ready.
oc -n nico-system patch job nico-configure-vault --type=merge -p '{"spec":{"suspend":false}}'
oc -n nico-system wait --for=condition=complete job/nico-configure-vault --timeout=600s
oc -n nico-system logs job/nico-configure-vault
```

## SSH console host key

Unsuspend the Job that provisions the SSH console's host key — it creates
the Secret if missing, and leaves an existing key alone on reruns, so the
console's host identity doesn't change across redeploys.

```bash
# This Job creates the SSH console host-key Secret if it is missing and preserves the existing key on reruns.
oc -n nico-system patch job nico-ensure-console-key --type=merge -p '{"spec":{"suspend":false}}'
oc -n nico-system wait --for=condition=complete job/nico-ensure-console-key --timeout=120s
oc -n nico-system logs job/nico-ensure-console-key
```

## NICo Core

With Vault configured and issuing certificates, install NICo Core itself.
Core needs its own scoped Vault token (created below if it doesn't already
exist, rather than handing it the root token), the generated site network
values, and the cluster's ingress domain so its gRPC API certificate
carries the right SAN. The last line creates the passthrough Route that
exposes that gRPC endpoint outside the cluster.

> [!IMPORTANT]
> **Flow is disabled for this bootstrap test.** The configured Flow image
> (`v0.0.1`) exits at startup because it rejects the chart's `--metrics-port`
> flag. Resolve the image and chart compatibility issue, then verify that Core
> installs with Flow enabled before removing the override below.

```bash
# Create a scoped 24-hour Vault token for Core if its Secret is missing.
if ! oc -n nico-system get secret nico-core-vault-token -o name >/dev/null 2>&1; then
  oc -n nico-system get secret vault-unseal-secret -o json |
    jq -er '.data["root-token"] | @base64d' |
    oc -n nico-system exec -i vault-0 -c vault -- sh -c '
      IFS= read -r VAULT_TOKEN
      export VAULT_TOKEN VAULT_ADDR=https://vault.nico-system.svc:8200
      exec vault token create -policy=nico-vault-policy -ttl=24h -field=token
    ' |
    jq -eRs '{apiVersion:"v1",kind:"Secret",metadata:{name:"nico-core-vault-token",namespace:"nico-system"},stringData:{token:(rtrimstr("\n"))}} | select(.stringData.token != "")' |
    oc create -f -
fi

cluster_domain=$(oc get ingresses.config.openshift.io cluster -o jsonpath='{.spec.domain}')

# Install NICo Core with the site values, API certificate names, and scoped Vault token.
HELM_NO_PLUGINS=1 helm upgrade --install nico-core ./components/infra-controller/helm \
  --namespace nico-system --wait --timeout 5m \
  -f charts/values/nico-core.yaml -f charts/values/generated/nico-core-generated.yaml \
  --set-string global.image.repository=ghcr.io/rh-ecosystem-edge/dsx-ai-factory/infra-controller-core \
  --set-string 'nico-api.certificate.extraDnsNames[0]=carbide-api.forge' \
  --set-string "nico-api.certificate.extraDnsNames[1]=nico-api-grpc-nico-system.${cluster_domain}" \
  --set-string nico-api.envFrom.vaultToken.secretName=nico-core-vault-token \
  --set-string nico-bmc-proxy.envFrom.vaultToken.secretName=nico-core-vault-token

oc -n nico-system get route nico-api-grpc >/dev/null 2>&1 ||
  oc -n nico-system create route passthrough nico-api-grpc --service=nico-api --port=grpc
```

`charts/values/nico-core.yaml` already supplies OpenShift-safe component
security contexts, so don’t null them on the command line.

## Deploy NICo Flow

NICo Flow is the site tier’s task, policy, and automation service. It runs in
its own `flow` namespace and must start after NICo Core and the cloud Temporal
service are available.

The site infrastructure chart creates the `flow` namespace and uses External
Secrets to sync the Crunchy PostgreSQL credentials from `nico-system` into
`flow` as `flow-db-credentials`. This avoids copying or editing the source
Secret manually.

```bash
oc wait --for=condition=Ready externalsecret/flow-db-credentials-eso \
  -n flow --timeout=120s

HELM_NO_PLUGINS=1 helm upgrade --install nico-flow \
  ./components/infra-controller/helm/nico-flow \
  --namespace flow \
  --wait --timeout 10m \
  -f charts/values/nico-flow.yaml

oc rollout status deployment/flow -n flow --timeout=120s
```

This waits for the credential sync, installs/upgrades the standalone
`nico-flow` Helm release, and waits for its Deployment to become ready.

## Next steps

With Vault unsealed, NICo Core and NICo Flow installed, and the Core gRPC
Route in place, proceed to
[Registering a site and deploying NICo](../12-site-registration/) to
connect this site to the cloud.
