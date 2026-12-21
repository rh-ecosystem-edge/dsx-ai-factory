# SPDX-FileCopyrightText: Copyright (c) 2025, NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
# Builds the fleetint-otelcol custom collector binary using the OTel Collector Builder (ocb).
#
# Build from the midstream repository root:
#   docker build -f docker/fia/otelcol/Dockerfile -t fleetint-otelcol:latest components/fia

FROM registry.access.redhat.com/ubi10/go-toolset:latest AS builder

USER root
ENV GOBIN=/usr/local/bin

# Install the OTel Collector Builder at the same version as our components.
RUN go install go.opentelemetry.io/collector/cmd/builder@v0.166.0
ENV CGO_ENABLED=0
ENV GOOS=linux

WORKDIR /src
# Copy only the collector sources required by the local module replacement.
COPY otelcol/otelcol-builder.yaml ./otelcol/otelcol-builder.yaml
COPY otelcol/auth/sakauth/ ./otelcol/auth/sakauth/

WORKDIR /src/otelcol
RUN builder --config=otelcol-builder.yaml --skip-compilation=false
RUN cp bin/fleetint-otelcol /bin/fleetint-otelcol

# ---

FROM registry.access.redhat.com/ubi10/ubi-minimal:latest

LABEL com.redhat.component-group="fia"

COPY --from=builder /bin/fleetint-otelcol /fleetint-otelcol

USER 65532:65532

EXPOSE 4318 13133

ENTRYPOINT ["/fleetint-otelcol"]
