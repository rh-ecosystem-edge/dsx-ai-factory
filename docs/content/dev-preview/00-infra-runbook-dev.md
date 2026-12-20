---
title: "Infrastructure runbook"
weight: 1
description: "Install the platform operators required by NICo Cloud and sites."
---

1. Install the cert-manager, Crunchy PostgreSQL, Red Hat build of Keycloak, External Secrets, MetalLB, and NMState operators.
2. Set up the shared certificate issuer and wait for it to become ready.

Complete this runbook once on a shared cloud and site cluster. If a site runs on a separate cluster, complete it again on that site cluster; disable the Red Hat build of Keycloak operator there unless Keycloak also runs on that cluster.

## Install platform operators

This stage installs operators and creates the shared certificate issuer. It does not create the Keycloak instance or any cloud or site application operands.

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

For a site-only cluster, disable the Red Hat build of Keycloak operator:

```bash
HELM_NO_PLUGINS=1 helm upgrade --install dsx-ai-factory-prereqs \
  ./charts/prereqs \
  --namespace dsx-ai-factory \
  --create-namespace \
  --wait --timeout 15m \
  --set rhbk.enabled=false

oc wait --for=condition=Ready \
  clusterissuer/nico-rest-ca-issuer --timeout=120s
```
