---
title: "Site runbook"
weight: 3
description: "Install and register a NICo site on OpenShift."
---

Complete the [Infrastructure runbook](../infra-runbook-dev/) on the site cluster before starting. On a cluster shared with NICo Cloud, it is already complete after the cloud installation.

1. Generate this site's Helm values from a local input file.
2. Install Vault, NATS, PostgreSQL, and the suspended bootstrap Jobs.
3. Initialize and unseal Vault, then create the bootstrap credential Secret.
4. Run the Vault configuration Job and wait for the certificate issuer to become ready.
5. Run the SSH console Job to create or reuse the host key.
6. Install NICo Core with a scoped Vault token and create its gRPC Route.
7. Run the site registration Job to create or reuse the registration Secret.
8. Install the NICo site agent and verify that its Temporal worker starts.

## Site values

```bash
# Creates /tmp/site-core-definitions.yaml, describing this site's networks,
# IP/VNI pools, and MetalLB/BGP peering. The next step reads this file to generate
# this site's Helm values.
# Edit every value below for your site before continuing.
cat > /tmp/site-core-definitions.yaml <<'EOF'
schemaVersion: 1

domain: nico.local                 # EDIT: this site's DNS domain
dpuPolicy: ignore                  # EDIT: "ignore" (no DPUs) or "manage" (real DPUs)
# fabricPrefixes:                  # EDIT: uncomment for FNN — tenant VPC prefixes only,
#   - 10.180.65.0/24               # never the admin or underlay networks below
#   - 10.181.0.0/24

networks:
  - name: admin                    # EDIT: required; at least one type: admin network
    type: admin
    prefix: 192.168.255.0/24       # EDIT (dummy OK if no admin network)
    gateway: 192.168.255.1
  # - name: bmc                    # EDIT: uncomment if you have BMC/iDRAC hardware
  #   type: underlay
  #   prefix: 10.0.0.0/24
  #   gateway: 10.0.0.254
  #   reserveFirst: 5
  # - name: inband                 # EDIT: uncomment for zero-DPU host in-band networking
  #   type: hostinband
  #   prefix: 10.0.1.0/24
  #   gateway: 10.0.1.254
  #   reserveFirst: 5
  #   allocationStrategy: reserved

pools:
  loIP: {start: 192.168.126.100, end: 192.168.126.150}        # EDIT: loopback IP pool
  vpcDpuLo: {start: 10.101.0.1, end: 10.101.0.254}            # EDIT: DPU loopback pool
  secondaryVtepIp: {start: 10.102.0.1, end: 10.102.0.254}     # EDIT: secondary VTEP pool
  vni: {start: 100000, end: 199999}                           # EDIT: VNI range
  vpcVni: {start: 0, end: 100}                                # EDIT: VPC VNI range
  externalVpcVni: {start: 300000, end: 399999}                # EDIT: external VPC VNI range
  vlanId: {start: 100, end: 4094}                             # EDIT: VLAN ID range
  fnnAsn: {start: 4200000000, end: 4200000254}                # EDIT: fabric ASN range

# fnn:                              # EDIT: uncomment for FNN fabric routing (needs fabricPrefixes above)
#   useVpcVrfLoopback: true
#   adminVpc:
#     enabled: true
#     vpcVni: 200000                # EDIT: from the vpcVni pool above
#     routingProfile:
#       internal: true
#       routeTargetImports: [{asn: 32325, vni: 245001}]
#   routingProfiles:
#     EXTERNAL:                     # EDIT: profile name must be UPPERCASE
#       internal: true
#       routeTargetImports: [{asn: 32325, vni: 245001}]
#       routeTargetsOnExports: [{asn: 32325, vni: 299999}]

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
    ntp: [192.168.100.9, 192.168.100.10, 192.168.100.11]  # EDIT: one per nico-ntp pod (3 by default)
  bgp:
    localASN: 65000                # EDIT: this cluster's ASN
    peerASN: 65001                 # EDIT: ToR/fabric ASN
    peerAddress: 192.168.1.1       # EDIT: ToR/fabric peering address
  # nodeNetwork:                   # EDIT: uncomment if using a dedicated provisioning NIC
  #   interface: ens1f0
  #   address: 10.0.2.5
  #   prefixLength: 24
EOF
```

```bash
# Render the per-site Helm values from site-core-definitions.yaml. Uses the
# same pinned image as the bootstrap Jobs (see bootstrap.image in
# charts/site-infra/values.yaml).
mkdir -p charts/values/generated

podman run --rm --user "$(id -u):$(id -g)" \
  -v "/tmp/site-core-definitions.yaml:/in/site-core-definitions.yaml:ro,Z" \
  -v "$PWD/charts/values/generated:/out:Z" \
  quay.io/rh-ee-skapon/nico-bootstrap@sha256:afecd387ec88b63c4f6179f5bd464e4d7923e6c8bfe85d70321ba007510037f1 \
  generate-site-values.py --in /in/site-core-definitions.yaml --out /out
```

## Site infrastructure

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
  --set-string 'vault.server.standalone.config=listener "tcp" {
  address = "[::]:8200"
  tls_cert_file = "/vault/userconfig/vault-tls/tls.crt"
  tls_key_file = "/vault/userconfig/vault-tls/tls.key"
  tls_client_ca_file = "/vault/userconfig/vault-tls/ca.crt"
}
storage "file" {
  path = "/vault/data"
}
disable_mlock = true'
```

```bash
oc -n nico-system wait --for=condition=Ready pod/vault-0 --timeout=150s
```

## Vault initialization and unseal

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

```bash
# This Job configures Vault’s secret stores, authentication, and access policies, then waits for the Vault-backed certificate issuer to become ready.
oc -n nico-system patch job nico-configure-vault --type=merge -p '{"spec":{"suspend":false}}'
oc -n nico-system wait --for=condition=complete job/nico-configure-vault --timeout=600s
oc -n nico-system logs job/nico-configure-vault
```

## SSH console host key

```bash
# This Job creates the SSH console host-key Secret if it is missing and preserves the existing key on reruns.
oc -n nico-system patch job nico-ensure-console-key --type=merge -p '{"spec":{"suspend":false}}'
oc -n nico-system wait --for=condition=complete job/nico-ensure-console-key --timeout=120s
oc -n nico-system logs job/nico-ensure-console-key
```

## NICo Core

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
  --set-string nico-bmc-proxy.envFrom.vaultToken.secretName=nico-core-vault-token \
  --set nico-api.containerSecurityContext=null \
  --set nico-pxe.containerSecurityContext=null \
  --set nico-flow.enabled=false

oc -n nico-system get route nico-api-grpc >/dev/null 2>&1 ||
  oc -n nico-system create route passthrough nico-api-grpc --service=nico-api --port=grpc
```

## Site registration

```bash
# Supply the shared Keycloak client credential from the cloud runbook if needed.
if ! oc -n nico-system get secret nico-site-registration-client -o name >/dev/null 2>&1; then
  oc -n nico-rest get secret keycloak-client-secret -o json |
    jq -ec '.data["keycloak-client-secret"] | select(type == "string" and length > 0) |
      {apiVersion:"v1",kind:"Secret",metadata:{name:"nico-site-registration-client",namespace:"nico-system"},data:{"client-secret":.}}' |
    oc create -f -
fi

# This Job looks up or creates the site in NICo Cloud and stores its registration details in a Secret for the site agent.
oc -n nico-system patch job nico-register-site --type=merge -p '{"spec":{"suspend":false}}'
oc -n nico-system wait --for=condition=complete job/nico-register-site --timeout=300s
oc -n nico-system logs job/nico-register-site
```

## NICo site agent

```bash
# Install the agent using the site UUID and registration Secret created by the registration Job. Then verify that its Temporal worker starts.
site_uuid=$(oc -n nico-system get secret site-registration \
  -o jsonpath='{.data.site-uuid}' | base64 -d)

test -n "$site_uuid" &&
  HELM_NO_PLUGINS=1 helm upgrade --install nico-rest-site-agent \
    ./components/infra-controller/helm/rest/nico-rest-site-agent \
    --namespace nico-system --wait --timeout 5m \
    -f charts/values/nico-rest-site-agent.yaml \
    --set-string "envConfig.CLUSTER_ID=$site_uuid" \
    --set-string "envConfig.TEMPORAL_SUBSCRIBE_NAMESPACE=$site_uuid" \
    --set bootstrap.enabled=false
```

```bash
# Verify the agent's Temporal certificate files are populated and its worker starts.
oc -n nico-system patch job nico-verify-site-agent --type=merge -p '{"spec":{"suspend":false}}'
oc -n nico-system wait --for=condition=complete job/nico-verify-site-agent --timeout=300s
oc -n nico-system logs job/nico-verify-site-agent
```
