---
title: "Deployment"
weight: 4
description: "Network setup, installing NICo and RMS, provisioning RHEL and OpenShift"
---

Deploying the Red Hat build of DSX AI Factory involves two distinct phases:

**Phase 1 — Management cluster setup** installs the NICo and RMS control plane
on an existing OpenShift cluster. NICo manages the full lifecycle of AI Factory
nodes from this cluster.

**Phase 2 — Workload provisioning** uses NICo to provision RHEL or OpenShift
on the bare-metal AI Factory compute nodes.

## Deployment sequence


