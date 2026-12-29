---
title: "Registering a site and deploying NICo"
weight: 12
---

[Deploying site infrastructure](../11-site-infra/) brought up NICo Core:
the site plane is alive, with its pools and networks, and a Vault-issued
identity. It also brought up NICo Flow, the site tier’s task, policy, and
automation service. But the site isn't connected to the cloud yet — two
worlds that don't know about each other:

- The **cloud** plane: the REST API, Keycloak, Temporal (`nico-rest`).
- The **site** plane: NICo Core, NICo Flow, DHCP, PXE, and DNS, all running
  next to the hardware (`nico-system` and `flow`).

This page is the handshake that connects them: registering this site with
the cloud, then deploying the **site-agent**, the component that dials
**out** from the site to the cloud so Temporal workflows can be driven
down onto it. Because the connection is site-initiated, a single central
cloud can manage many remote sites without needing inbound access to any
of them.

## Site registration

The registration Job authenticates to the cloud as the same `ncx-service`
Keycloak client the cloud bootstrap step created, so the credential is
copied into this namespace first if it isn't already here. Unsuspending
the Job then looks up or creates this site in NICo Cloud — the first time
a named `Site` resource exists, versus the org/provider/tenant created
earlier — and writes the resulting site UUID and registration details into
a Secret the site-agent reads next.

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

> **Idempotent.** If the site already exists, the Job reuses it rather
> than failing, so it's safe to re-run.

## NICo site agent

With a site UUID in hand, install the site-agent scoped to it: `CLUSTER_ID`
and the Temporal subscribe namespace are both set to the site UUID, so the
agent subscribes to the Temporal namespace the registration step created
for this site specifically. `bootstrap.enabled=false` because registration
already happened above — this install only needs to run the agent itself.
The agent also dials NICo Flow over mTLS for task, policy, and automation
calls.
The verification Job that follows confirms the agent actually got its
Temporal mTLS certificates and that its worker started — i.e. that the
site → cloud dial-out succeeded, not just that the pod is `Running`.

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

## How it fits together

```text
    tenant
      │
nico-rest  (enqueues a workflow)
      │
   Temporal           (namespace = site UUID)
      │
  site-agent          (the bridge — dials out, site → cloud)
      │  gRPC mTLS :1079
      ▼
  nico-api (Core)  ──►  DHCP / PXE / DNS / BMC proxy  ──►  hardware
```

## Next steps

With NICo Core registered and the site-agent connected, the site is ready
to point at real hardware. Proceed to [Deploying RHEL](../20-rhel/) to
provision the first AI Factory compute nodes.
