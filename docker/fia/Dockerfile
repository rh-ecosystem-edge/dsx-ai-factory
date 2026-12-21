# Build context: components/fia/
FROM registry.access.redhat.com/ubi10/go-toolset:latest AS build

USER root
RUN dnf install -y ca-certificates git gcc glibc-devel && dnf clean all

WORKDIR /src

COPY go.mod go.sum ./
# Local replace target must exist before go mod download (replace => ./third_party/fleet-intelligence-sdk).
COPY third_party/fleet-intelligence-sdk ./third_party/fleet-intelligence-sdk

RUN go mod download

COPY . .

ARG TARGETOS=linux
ARG TARGETARCH
ARG BUILD_TIMESTAMP=""
ARG VERSION="0.0.1+container"
ARG REVISION=""

RUN CGO_ENABLED=1 GOOS=${TARGETOS} GOARCH=${TARGETARCH:-$(go env GOARCH)} \
  go build -trimpath \
    -ldflags "-s -w \
      -X github.com/dsx-ai-factory/fleet-intelligence-agent/internal/version.BuildTimestamp=${BUILD_TIMESTAMP} \
      -X github.com/dsx-ai-factory/fleet-intelligence-agent/internal/version.Version=${VERSION} \
      -X github.com/dsx-ai-factory/fleet-intelligence-agent/internal/version.Revision=${REVISION} \
      -X github.com/dsx-ai-factory/fleet-intelligence-agent/internal/version.Package=github.com/dsx-ai-factory/fleet-intelligence-agent" \
    -o /out/fleetint ./cmd/fleetint

FROM registry.access.redhat.com/ubi10/ubi-minimal:latest AS runtime

LABEL com.redhat.component-group="fia"

ARG DCGM_VERSION=4.4.2-1

RUN set -eux; \
  case "$(uname -m)" in \
    x86_64) cuda_arch=x86_64 ;; \
    aarch64) cuda_arch=sbsa ;; \
    *) echo "Unsupported architecture: $(uname -m)" >&2; exit 1 ;; \
  esac; \
  curl -fsSL "https://developer.download.nvidia.com/compute/cuda/repos/rhel10/${cuda_arch}/cuda-rhel10.repo" \
    -o /etc/yum.repos.d/cuda-rhel10.repo; \
  microdnf install -y --setopt=install_weak_deps=0 \
    ca-certificates openssl-libs openssl bash sudo kmod util-linux \
    dmidecode pciutils "datacenter-gpu-manager-4-core-${DCGM_VERSION}" \
    nvattest libcorelib1; \
  microdnf clean all

COPY --from=build /out/fleetint /usr/bin/fleetint

# Runs as root: the agent needs privileged access to dmidecode/pciutils/kmod
# for hardware and GPU inventory collection. The Helm chart's pod
# securityContext (privileged: true, runAsUser: 0) and OpenShift SCC
# rolebinding grant this at deploy time; this is set explicitly here to
# match rather than rely on the base image's default.
USER 0

EXPOSE 15133
VOLUME ["/var/lib/fleetint"]

ENTRYPOINT ["/usr/bin/fleetint"]
CMD ["run"]
