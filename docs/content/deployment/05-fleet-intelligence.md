---
title: "Deploying NVIDIA Fleet Intelligence"
weight: 6
---

## Install the agent

Install the certified NVIDIA GPU Operator and enable standalone DCGM HostEngine
(`spec.dcgm.enabled: true` in its ClusterPolicy). The FIA DaemonSet targets
GPU nodes labeled for standalone DCGM. The Helm installer needs permission to
bind the OpenShift `privileged` SCC role to the agent service account.

From the repository root, build the local chart dependency and install FIA.
The example uses the published AMD64 test image. Set the repository and tag to
match your build and node architecture.

```bash
helm dependency build charts/fia --skip-refresh
helm upgrade --install fia charts/fia -n fia --create-namespace \
  --set openshift.grantPrivilegedSCC=true \
  --set-string fleet-intelligence-agent.image.repository=quay.io/rh-ee-skapon/fleetint \
  --set-string fleet-intelligence-agent.image.tag=ubi10-amd64
```

## Enroll with NVIDIA Fleet Intelligence

In the [Fleet Intelligence portal](https://fleet-intelligence.ngc.nvidia.com/),
choose **In-Band Agent**. Generate an enrollment token and copy the URL from
`--endpoint` in the onboarding command. Save the token in a private file and
set `FIA_ENROLL_ENDPOINT` to that URL.

```bash
oc -n fia create secret generic fia-enrollment --from-file=token=/path/to/token
helm upgrade fia charts/fia -n fia --reuse-values \
  --set fleet-intelligence-agent.enroll.enabled=true \
  --set-string "fleet-intelligence-agent.enroll.endpoint=${FIA_ENROLL_ENDPOINT:?}" \
  --set-string fleet-intelligence-agent.enroll.tokenSecretName=fia-enrollment
oc -n fia get daemonsets,pods
```

Enrollment runs when an agent Pod starts. Verify the node appears in the Fleet
Intelligence dashboard. A DaemonSet with `DESIRED=0` has no eligible nodes.

## Optional OpenTelemetry gateway

To route agent telemetry through the gateway, obtain a gateway Service API Key
(SAK), its enrollment URL, and the backend OTLP/HTTP base URL from your Fleet
administrator. Save the SAK in a private file and set
`FIA_GATEWAY_ENROLL_ENDPOINT` and `FIA_BACKEND_ENDPOINT` to those URLs.

```bash
oc -n fia create secret generic fia-gateway-sak --from-file=sak-token=/path/to/sak
helm upgrade fia charts/fia -n fia --reuse-values \
  --set fleet-intelligence-agent.otelGateway.enabled=true \
  --set-string fleet-intelligence-agent.otelGateway.image.repository=quay.io/rh-ee-skapon/fleetint-otelcol \
  --set-string fleet-intelligence-agent.otelGateway.image.tag=ubi10-amd64 \
  --set-string fleet-intelligence-agent.otelGateway.enroll.existingSecret=fia-gateway-sak \
  --set-string "fleet-intelligence-agent.otelGateway.enroll.endpoint=${FIA_GATEWAY_ENROLL_ENDPOINT:?}" \
  --set-string "fleet-intelligence-agent.otelGateway.backendEndpoint=${FIA_BACKEND_ENDPOINT:?}"
oc -n fia get deployments,pods
```

The gateway enrolls at startup and needs a working backend to become ready.
