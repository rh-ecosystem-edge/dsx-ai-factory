---
title: "Deploying DSX AI Factory Overview"
weight: 1
---

This section guides you through deploying the Red Hat build of DSX AI Factory
on an OpenShift management cluster. The deployment follows a fixed sequence of
Helm releases across three namespaces:

| Namespace | What runs there |
|---|---|
| `nico-rest` | NICo REST plane, Temporal, Keycloak RHBK, Crunchy PG (cloud) |
| `nico-system` | NICo Core, Vault, NATS, Crunchy PG (site), RMS |
| `rhbk-operator` | Keycloak operator |

Each chapter below runs its commands directly against `oc`/`helm` — nothing
here depends on the repository's `Makefile`, so every step is visible and
reproducible on its own.

## Before you begin

Verify these before starting the first chapter:

| Requirement | Why |
|---|---|
| `oc`, `helm`, `curl`, `jq`, `ssh-keygen` on `PATH` | Used directly by the commands in every chapter |
| Helm **3.12+** | Helm 4 isn't supported yet — a values-merge regression ([helm/helm#32093](https://github.com/helm/helm/issues/32093)) stops `null` overrides from removing subchart defaults, which several charts here rely on |
| Logged in to the target cluster (`oc whoami` succeeds) | All commands act on the currently logged-in cluster |
| A default `StorageClass` | PostgreSQL, Vault, and NATS all provision PVCs; without one, those installs hang waiting for storage |
| The cluster's `*.apps.<cluster_domain>` Route hostnames resolve from wherever you run these commands | Add host entries for the Routes if needed |

## What's next

**Management cluster deployment** — run these in order:

1. [Network prerequisites](../01-network-prerequisites/) — configure the
   ToR switch VLANs/SVIs, DHCP relay, and the management cluster's
   provisioning subinterface, before installing anything.
2. [Deploying Cluster Controllers](../02-cluster-conrollers/) — install the
   platform operators (cert-manager, Crunchy PostgreSQL, RHBK Keycloak,
   External Secrets, MetalLB, NMState) and the shared certificate issuer
   every later release depends on.
3. [Deploying cloud api layer](../03-cloud-api/) — stand up the cloud
   tier's backing services (PostgreSQL, Keycloak, Temporal) and the NICo
   REST API, then bootstrap the organization.
4. [Deploying site infrastructure](../11-site-infra/) — generate this
   site's network definition, install Vault/NATS/the site PostgreSQL
   cluster, initialize Vault, and install NICo Core.
5. [Registering a site and deploying NICo](../12-site-registration/) —
   register the site with the cloud and deploy the site-agent that
   connects the two.

Once the management cluster is fully operational, provision AI Factory
compute nodes:

- [Deploying RHEL](../21-rhel/) — NICo drives a registered bare-metal node
  from power-on through hardware validation to a running RHEL install.
- [Deploying OpenShift](../22-openshift/) — NICo installs RHCOS and
  delivers the worker ignition from an existing OpenShift workload
  cluster, turning bare-metal nodes into OpenShift workers.
