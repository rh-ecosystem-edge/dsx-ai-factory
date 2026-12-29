---
title: "Deploying NVSentinel"
weight: 30
---

NVSentinel monitors GPU and NIC health on the AI Factory compute nodes and
can quarantine or drain a node when it detects a fatal fault. It runs on the
**OpenShift workload cluster** NICo provisions (see
[Deploying OpenShift](../03-openshift/)) — not on the management cluster the
rest of this deployment guide targets.

## Prerequisites

- A workload OpenShift cluster with worker nodes provisioned by NICo (see
  [Deploying OpenShift](../03-openshift/))
- The **NVIDIA GPU Operator** and **NVIDIA Network Operator** installed on
  that cluster via OperatorHub (step 4 of
  [Deploying OpenShift](../03-openshift/#step-4--install-gpu-and-network-operator-on-the-workload-cluster)).
  NVSentinel's `gpu-health-monitor` reads GPU telemetry through the GPU
  Operator's DCGM service.
- A dynamic storage provisioner for NVSentinel's MongoDB (Percona) data —
  `gp3-csi`/`gp2-csi` on AWS ROSA, or your platform's equivalent.

No other manual cluster prerequisite is required for a standard,
internet-connected OpenShift cluster — NVSentinel's chart installs its own
Percona MongoDB CRDs automatically on first install (Helm installs a
subchart's `crds/` directory the same as a top-level chart's).

## Step 1 — Deploy the OpenShift SCC add-on

```bash
HELM_NO_PLUGINS=1 helm upgrade --install nvsentinel-infra \
  ./charts/nvsentinel-infra \
  --namespace nvsentinel \
  --create-namespace \
  --wait --timeout 10m
```

This installs `charts/nvsentinel-infra/`, which grants the built-in
`privileged` SCC to the specific ServiceAccounts NVSentinel's host-access
daemonsets run as (`platform-connectors`, `metadata-collector`, and the
namespace's `default` ServiceAccount — the last because upstream's
`gpu-health-monitor` and `syslog-health-monitor` daemonsets don't define
their own ServiceAccount). It does **not** grant `privileged` to every
ServiceAccount in the namespace.

## Step 2 — Deploy NVSentinel

```bash
HELM_NO_PLUGINS=1 helm upgrade --install nvsentinel \
  ./components/nvsentinel/distros/kubernetes/nvsentinel \
  --namespace nvsentinel \
  --wait --timeout 10m \
  -f charts/values/nvsentinel.yaml
```

This installs the upstream NVSentinel chart, unmodified, with
`charts/values/nvsentinel.yaml` as the Red Hat override file (OpenShift
SELinux type, GPU Operator's DCGM service endpoint, Percona `platform:
openshift`, our own built images). On a **Single Node OpenShift** cluster,
layer the SNO overlay on top:

```bash
HELM_NO_PLUGINS=1 helm upgrade --install nvsentinel \
  ./components/nvsentinel/distros/kubernetes/nvsentinel \
  --namespace nvsentinel \
  --wait --timeout 10m \
  -f charts/values/nvsentinel.yaml \
  -f charts/values/nvsentinel-sno.yaml
```

The SNO overlay right-sizes the MongoDB replset to a single member instead
of three, since a 3-way host anti-affinity replset cannot schedule on one
node.

> **Note:** `nvhv-health-monitor` ships **disabled** upstream and is not
> covered by our 29 built images. Its chart requires a separate
> `nvhv.image.repository` (NVIDIA's NVHV tool, not the health-monitor binary
> itself) with no default — enabling it without building and setting that
> image yourself fails `helm template`/`helm install` with `nvhv.image.repository
> is required: build an NVHV image from a pinned NVHV release and set it`.
> Leave it disabled unless you have that image.

### Verify the deployment

```bash
oc get pods -n nvsentinel
oc get psmdb -n nvsentinel
```

`platform-connectors` should reach `1/1 Running` — it depends on MongoDB
being reachable, so it's the best signal the deployment is healthy end to
end. Confirm the SCC binding actually took effect on the pods that need it:

```bash
oc get pod -n nvsentinel -o jsonpath='{range .items[*]}{.metadata.name}{"\t"}{.metadata.annotations.openshift\.io/scc}{"\n"}{end}'
```

GPU-dependent daemonsets (`gpu-health-monitor`, `metadata-collector`,
`syslog-health-monitor`) only schedule on nodes the GPU Operator has labeled
as GPU-present with the driver installed — `0/0` desired/ready for these on
a cluster with no GPU nodes is expected, not a failure.

## Enabling fault quarantine and node draining

`fault-quarantine` and `node-drainer` ship **disabled** in
`charts/values/nvsentinel.yaml` by design: cordoning or draining a node is a
disruptive action, and it should be a deliberate, separate step taken once
you've confirmed NVSentinel's telemetry is flowing correctly — not something
that happens automatically on first install. On a single-node cluster this
matters even more, since cordoning or draining the only node blocks
scheduling entirely.

Once telemetry looks correct, enable both:

```bash
helm upgrade nvsentinel components/nvsentinel/distros/kubernetes/nvsentinel \
  -n nvsentinel \
  -f charts/values/nvsentinel.yaml \
  --set global.faultQuarantine.enabled=true \
  --set global.nodeDrainer.enabled=true
```

Have a recovery procedure ready before enabling this in a real environment —
know how to uncordon a node and clear a quarantine label
(`nvsentinel.dgxc.nvidia.com/managed=false` on the `Node` disables management
for that node) in case a rule fires more broadly than intended.

## Troubleshooting: restricted or disconnected registries

NVSentinel's MongoDB backing store (the `mongodb-store` subchart's Percona
mode) references several images by short, unqualified name (e.g.
`percona/percona-server-mongodb`, `bitnamilegacy/mongodb-exporter`). On a
standard, internet-connected OpenShift cluster these resolve and pull
without any extra configuration — confirmed on a live test deployment. On a
**disconnected or registry-restricted** cluster, mirror these (and our own
`ghcr.io/rh-ecosystem-edge/dsx-ai-factory/nvsentinel-*` images) using
OpenShift's standard
[`ImageDigestMirrorSet`](https://docs.openshift.com/container-platform/latest/openshift_images/image-configuration.html)
mechanism rather than a hand-authored `MachineConfig` — this is the
Red-Hat-supported way to redirect image pulls cluster-wide, and avoids
fighting with the Machine Config Operator's own management of
`/etc/containers/registries.conf`.

## Future upgrades

Helm's bundled-CRD mechanism (`crds/` in the `psmdb-operator` subchart) only
installs on the *first* `helm install` — it never updates on `helm upgrade`.
If a future bump of the `mongodb-store` → `psmdb-operator` subchart ships a
changed CRD schema, apply it manually first:

```bash
kubectl apply --server-side -f components/nvsentinel/distros/kubernetes/nvsentinel/charts/mongodb-store/charts/psmdb-operator/crds/crd.yaml
```

`--server-side` is required specifically here — Percona's CRD is large
enough that a normal client-side `kubectl apply` exceeds the
`last-applied-configuration` annotation size limit.

## Next steps

With NVSentinel deployed, proceed to [Operations](../../operations/) for
day-2 GPU health monitoring and node-fault response procedures.
