---
title: "Deploying cluster controllers"
weight: 3
---

This step installs the platform operators that every later NICo release —
cloud and site — depends on, and sets up the shared certificate issuer. It
does not create the Keycloak instance or any cloud or site application
operands; those come later.

## Platform operators

| Operator | Purpose |
|---|---|
| cert-manager | Issues and renews the TLS certificates NICo's internal services use |
| Crunchy PostgreSQL | Operator for the PostgreSQL clusters backing NICo cloud and site state |
| Red Hat build of Keycloak (RHBK) | Identity provider (OIDC) for the NICo REST API and UI |
| External Secrets Operator (ESO) | Syncs secrets — such as database credentials and the root CA — across namespaces |
| MetalLB | Hands out LoadBalancer IPs for NICo's provisioning services on bare-metal/on-prem clusters |
| NMState | Declaratively configures node network interfaces, e.g. the provisioning VLAN subinterface |

## Fetch chart dependencies

The `cloud-infra` chart used in [Deploying cloud api layer](../10-cloud-api/)
vendors Temporal as an external Helm dependency rather than bundling it.
Fetch it once now, so that later step doesn't fail on a missing dependency:

```bash
helm repo add temporal https://go.temporal.io/helm-charts
helm dependency build ./charts/cloud-infra
```

## Install platform operators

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

## Next steps

Proceed to [Deploying cloud api layer](../03-cloud-api/).
