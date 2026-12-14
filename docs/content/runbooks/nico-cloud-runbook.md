---
title: "Cloud runbook"
weight: 1
description: "Install and bootstrap NICo Cloud on OpenShift."
---

## Management cluster prerequisites

Install the cert-manager, Crunchy PostgreSQL, Red Hat build of Keycloak, External Secrets, MetalLB, and NMState operators and set up the shared certificate issuer.

```bash
oc whoami

HELM_NO_PLUGINS=1 helm upgrade --install dsx-ai-factory-prereqs \
  ./charts/prereqs \
  --namespace dsx-ai-factory \
  --create-namespace \
  --wait --timeout 15m

oc wait --for=condition=Ready \
  clusterissuer/nico-rest-ca-issuer --timeout=120s
```

## Cloud infrastructure

Install PostgreSQL, Keycloak, Temporal, the cloud Routes, and the suspended cloud bootstrap Job.

```bash
# Generate the shared Keycloak client credential for both cloud releases.
umask 077
keycloak_client_secret_file=$(mktemp)
openssl rand -hex 32 | tr -d '\n' > "$keycloak_client_secret_file"

HELM_NO_PLUGINS=1 helm upgrade --install nico-rest-infra \
  ./charts/cloud-infra \
  --namespace nico-rest \
  --create-namespace \
  --wait --timeout 10m \
  --set-file "nico-rest-common.secrets.keycloakClientSecret.value=$keycloak_client_secret_file"

oc -n rhbk-operator wait --for=condition=Done \
  keycloakrealmimport/nico-realm --timeout=5m
```

## NICo REST application

Install the REST API, workflow workers, site manager, certificate manager, and database migration Job. Reuse the credential file from the cloud infrastructure step.

```bash
cluster_domain=$(oc get ingresses.config.openshift.io cluster \
  -o jsonpath='{.spec.domain}')

HELM_NO_PLUGINS=1 helm upgrade --install nico-rest \
  ./components/infra-controller/helm/rest/nico-rest \
  --namespace nico-rest \
  --wait --timeout 10m \
  -f charts/values/nico-rest.yaml \
  --set-file nico-rest-api.caBundle=<(oc -n cert-manager get secret nico-root-ca-secret \
    -o jsonpath='{.data.ca\.crt}' | base64 -d) \
  --set-string "nico-rest-api.config.keycloak.externalBaseURL=https://keycloak-rhbk-operator.${cluster_domain}" \
  --set-file "nico-rest-common.secrets.keycloakClientSecret.value=$keycloak_client_secret_file" \
  --set-string global.image.repository=ghcr.io/rh-ecosystem-edge/dsx-ai-factory \
  --set-string global.image.tag=latest

oc -n nico-rest rollout status deployment/nico-rest-api --timeout=120s
```

## Cloud organization bootstrap

Resume the bootstrap Job after the REST API rollout. The Job patches the Keycloak Route CA and initializes the NICo infrastructure provider and tenant.

```bash
oc -n nico-rest patch job nico-bootstrap-cloud \
  --type=merge -p '{"spec":{"suspend":false}}'

oc -n nico-rest wait --for=condition=complete \
  job/nico-bootstrap-cloud --timeout=600s
```
