{{/*
SPDX-FileCopyrightText: Copyright (c) 2026 Red Hat, Inc. All rights reserved.
SPDX-License-Identifier: Apache-2.0
*/}}

{{- define "nvidia-infra-controller-cloud-infra.labels" -}}
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/part-of: nico-cloud
helm.sh/chart: {{ .Chart.Name }}-{{ .Chart.Version }}
{{- end }}

{{- define "nvidia-infra-controller-cloud-infra.namespace" -}}
{{ .Release.Namespace }}
{{- end }}

{{/*
The cluster's apps wildcard domain, e.g. apps.example.com. Empty when the
cluster's Ingress config isn't reachable (e.g. `helm template` run without
a cluster connection) — callers must guard against an empty result.
*/}}
{{- define "nvidia-infra-controller-cloud-infra.clusterDomain" -}}
{{- $ingress := lookup "config.openshift.io/v1" "Ingress" "" "cluster" -}}
{{- if $ingress -}}
{{ $ingress.spec.domain }}
{{- end -}}
{{- end }}
