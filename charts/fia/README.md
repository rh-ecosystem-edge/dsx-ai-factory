# Fleet Intelligence Agent on OpenShift

Build the chart dependency from the checked-out FIA submodule. To install or
upgrade the existing `fia` release with the SCC opt-in and the amd64 agent
image, run these commands from the parent repository root. Set the
repository and tag to the agent image you built (see `docker/fia/Dockerfile`).

```bash
helm dependency build charts/fia
helm upgrade --install fia charts/fia --namespace fia --create-namespace \
  --set openshift.grantPrivilegedSCC=true \
  --set-string fleet-intelligence-agent.image.repository=<your-registry>/fleetint \
  --set-string fleet-intelligence-agent.image.tag=ubi10-amd64
```

Agent values from the standalone chart belong under `fleet-intelligence-agent`
in the umbrella chart. Pass any existing overrides under that key when
upgrading. The SCC grant defaults to disabled. When enabled, the release
creates a namespace-scoped RoleBinding for the agent's dedicated service
account. The Helm installer needs permission to bind
`system:openshift:scc:privileged`.
