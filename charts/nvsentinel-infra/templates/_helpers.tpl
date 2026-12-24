{{/*
SPDX-FileCopyrightText: Copyright (c) 2026 Red Hat, Inc. All rights reserved.
SPDX-License-Identifier: Apache-2.0
*/}}

{{- define "nvsentinel-infra.labels" -}}
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/part-of: nvsentinel
helm.sh/chart: {{ .Chart.Name }}-{{ .Chart.Version }}
{{- end }}

{{/*
OCP CLI image for the Percona operator readiness hook.
*/}}
{{- define "nvsentinel-infra.ocpCliImage" -}}
{{- if .Values.ocpCliImage }}
{{- .Values.ocpCliImage }}
{{- else }}
{{- $clusterVersion := lookup "config.openshift.io/v1" "ClusterVersion" "" "version" }}
{{- if and $clusterVersion $clusterVersion.status $clusterVersion.status.desired $clusterVersion.status.desired.version }}
{{- $fullVersion := $clusterVersion.status.desired.version }}
{{- $minorVersion := regexFind "^[0-9]+\\.[0-9]+" $fullVersion }}
{{- printf "quay.io/openshift/origin-cli:%s" $minorVersion }}
{{- else }}
{{- "quay.io/openshift/origin-cli:latest" }}
{{- end }}
{{- end }}
{{- end }}
