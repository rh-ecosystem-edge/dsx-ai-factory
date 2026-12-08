{{/*
SPDX-FileCopyrightText: Copyright (c) 2026 Red Hat, Inc. All rights reserved.
SPDX-License-Identifier: Apache-2.0
*/}}

{{- define "nvsentinel-infra.labels" -}}
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/part-of: nvsentinel
helm.sh/chart: {{ .Chart.Name }}-{{ .Chart.Version }}
{{- end }}
