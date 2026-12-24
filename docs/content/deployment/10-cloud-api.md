---
title: "Deploying cloud api layer"
weight: 10
---

![NICo cloud tier architecture](/images/nico-cloud-architecture.png)

NICo has **two tiers**, by design, so one central API can manage many
datacenters. The **site** tier is the controller that runs next to the hardware
(covered later); the **cloud** tier is the shared, central layer which includes the REST API,
identity, workflow engine, and their databases. The cloud tier can sit far away and
serve many sites at once.

This page installs the cloud tier's backing services (PostgreSQL, Keycloak,
Temporal), the NICo REST API itself, and then bootstraps the organization.
Everything lands in the `nico-rest` namespace (plus the Keycloak operand in
`rhbk-operator`).

> **This step must complete — including the bootstrap job — before
> deploying NICo Core.** NICo Core connects to these services at startup and
> will crash-loop if they are absent.

Run all commands in the same shell session — later steps reuse variables set
earlier.

## Step 1 — Check whether Route certificates are needed

This sets `cluster_domain` and `self_signed_ingress`.

```bash
cluster_domain=$(oc get ingresses.config.openshift.io cluster \
  -o jsonpath='{.spec.domain}')

if [ -z "$(oc get ingresscontroller default -n openshift-ingress-operator \
  -o jsonpath='{.spec.defaultCertificate.name}' 2>/dev/null)" ]; then
  self_signed_ingress=true
else
  self_signed_ingress=false
fi
```

## Step 2 — Provision cloud dependencies

This installs the PostgreSQL cluster, the Keycloak instance and realm,
Temporal, the cloud Routes, and the (suspended) cloud bootstrap Job.

The commands below first generate a Keycloak client secret, held in a
temporary file so it never touches disk persistently, and pass it to Helm
with `--set-file` rather than `--set` so it never lands in shell history or
the Helm release's plain values. The same file is reused in Step 3, since
both releases must agree on the same client secret. If needed, the extra
flags issue trusted Route certificates and configure bootstrap CA trust.
Installing the chart then waits for the Helm release itself to roll out;
the final `oc wait` goes a step further and blocks until Keycloak has
actually finished importing the `nico` realm — without it, the next step
could start talking to Keycloak before the realm it depends on exists.

```bash
# Generate the shared Keycloak client credential for both cloud releases.
umask 077
keycloak_client_secret_file=$(mktemp)
openssl rand -hex 32 | tr -d '\n' > "$keycloak_client_secret_file"

self_signed_flags=()
if [ "$self_signed_ingress" = true ]; then
  self_signed_flags=(
    --set routeCertificates.enabled=true
    --set bootstrap.config.tls.caSecretRef.namespace=cert-manager
    --set bootstrap.config.tls.caSecretRef.name=nico-root-ca-secret
    --set bootstrap.config.tls.caSecretRef.key=ca.crt
  )
fi

HELM_NO_PLUGINS=1 helm upgrade --install nico-rest-infra \
  ./charts/cloud-infra \
  --namespace nico-rest \
  --create-namespace \
  --wait --timeout 10m \
  --set-file "nico-rest-common.secrets.keycloakClientSecret.value=$keycloak_client_secret_file" \
  "${self_signed_flags[@]}"

oc -n rhbk-operator wait --for=condition=Done \
  keycloakrealmimport/nico-realm --timeout=5m
```

## Step 3 — Deploy NICo REST

This installs the REST API, workflow workers, site manager, certificate
manager, and the database migration Job.

The REST API is told Keycloak's externally-reachable URL
(`keycloak-rhbk-operator.<cluster_domain>`, using `$cluster_domain` from
Step 1) rather than an in-cluster service address — the REST API talks to
Keycloak over that external route, not a Service DNS name. `--set-file
nico-rest-api.caBundle` feeds in the cluster's own root CA (read directly
from the `cert-manager` namespace) so the REST API trusts that route's
certificate. The Keycloak client secret file from Step 2 is passed again,
so this release authenticates as the same client Step 2 provisioned.

```bash
HELM_NO_PLUGINS=1 helm upgrade --install nico-rest \
  ./components/infra-controller/helm/rest/nico-rest \
  --namespace nico-rest \
  --wait --timeout 10m \
  -f charts/values/nico-rest.yaml \
  --set-file nico-rest-api.caBundle=<(oc -n cert-manager get secret nico-root-ca-secret \
    -o jsonpath='{.data.ca\.crt}' | base64 -d) \
  --set-string "nico-rest-api.config.keycloak.externalBaseURL=https://keycloak-rhbk-operator.${cluster_domain}" \
  --set-file "nico-rest-common.secrets.keycloakClientSecret.value=$keycloak_client_secret_file" \
  --set-string global.image.repository=ghcr.io/rh-ecosystem-edge/dsx-ai-factory
```

The values file already pins a compatible image tag, so don’t override it with
`latest`.

## Step 4 — Bootstrap cloud organization

Step 2 created the `nico-bootstrap-cloud` Job already, suspended — it can't
run until the REST API from Step 3 is actually up. Unsuspending it runs
`scripts/bootstrap/cloud-bootstrap.py`, which performs these steps in
order:

1. Read and schema-validate its bootstrap config
   (`cloud-bootstrap.yaml`), then load Kubernetes API credentials
   (in-cluster service account).
2. Patch the Keycloak Route (`rhbk-operator/keycloak`) with the CA
   certificate from `cert-manager/nico-root-ca-secret`, so OpenShift's
   router can terminate TLS against the RHBK operator's self-signed
   certificate. Without this the route returns HTTP 503.
3. Read the Keycloak admin credentials from
   `rhbk-operator/keycloak-admin-secret`.
4. Request a Keycloak admin token from the `master` realm, retrying for
   up to ~2.5 minutes (30 attempts, 5s apart) while Keycloak finishes
   starting.
5. Look up the `ncx-service` client in the `nico` realm, retrying on the
   same schedule while the realm import completes.
6. Read that client's secret from Keycloak, then request a
   client-credentials service token for it.
7. Call the NICo REST API's `/v2/org/ncx/nico/infrastructure-provider/current`
   and `/v2/org/ncx/nico/tenant/current` endpoints using that token —
   these lazily create the Infrastructure Provider and the default Tenant
   if they don't already exist.

```bash
oc -n nico-rest patch job nico-bootstrap-cloud \
  --type=merge -p '{"spec":{"suspend":false}}'

oc -n nico-rest wait --for=condition=complete \
  job/nico-bootstrap-cloud --timeout=600s

oc -n nico-rest logs job/nico-bootstrap-cloud
```

> **If the Job fails on the Keycloak admin token step**, check that the
> route patch in step 2 of the script actually applied — a 503 from the
> Keycloak route is the most common cause.

## Next steps

Proceed to [Deploying site infrastructure](../11-site-infra/).
