---
title: "Site runbook"
weight: 2
description: "Install and register a NICo site on OpenShift."
---

1. Install Vault, NATS, PostgreSQL, and the suspended bootstrap Jobs.
2. Initialize and unseal Vault, then create the bootstrap credential Secret.
3. Run the Vault configuration Job and wait for the certificate issuer to become ready.
4. Run the SSH console Job to create or reuse the host key.
5. Install NICo Core with a scoped Vault token and create its gRPC Route.
6. Run the site registration Job to create or reuse the registration Secret.
7. Install the NICo site agent and verify that its Temporal worker starts.

## Site infrastructure

```bash
# Installs Vault, NATS, and the site’s Crunchy PostgreSQL cluster, along # with TLS certificates and the four suspended site bootstrap Jobs.

HELM_NO_PLUGINS=1 helm upgrade --install nico-site-infra ./charts/site-infra \
  --namespace nico-system \
  --create-namespace \
  --timeout 15m \
  -f charts/values/infra-site-defaults.yaml \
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
```

## SSH console host key

```bash
# This Job creates the SSH console host-key Secret if it is missing and preserves the existing key on reruns.
oc -n nico-system patch job nico-ensure-console-key --type=merge -p '{"spec":{"suspend":false}}'
oc -n nico-system wait --for=condition=complete job/nico-ensure-console-key --timeout=120s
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
  -f charts/values/nico-core.yaml -f charts/values/nico-core-defaults.yaml \
  --set-string global.image.repository=ghcr.io/rh-ecosystem-edge/dsx-ai-factory/infra-controller-core \
  --set-string 'nico-api.certificate.extraDnsNames[0]=carbide-api.forge' \
  --set-string "nico-api.certificate.extraDnsNames[1]=nico-api-grpc-nico-system.${cluster_domain}" \
  --set-string nico-api.envFrom.vaultToken.secretName=nico-core-vault-token \
  --set-string nico-bmc-proxy.envFrom.vaultToken.secretName=nico-core-vault-token \
  --set nico-flow.enabled=false

oc -n nico-system get route nico-api-grpc >/dev/null 2>&1 ||
  oc -n nico-system create route passthrough nico-api-grpc --service=nico-api --port=grpc

oc -n nico-system rollout status deployment/nico-api --timeout=120s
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

oc -n nico-system rollout status statefulset/nico-rest-site-agent --timeout=120s
```

```bash
# Verify the agent's Temporal certificate files are populated and its worker starts.
oc -n nico-system patch job nico-verify-site-agent --type=merge -p '{"spec":{"suspend":false}}'
oc -n nico-system wait --for=condition=complete job/nico-verify-site-agent --timeout=300s
```
