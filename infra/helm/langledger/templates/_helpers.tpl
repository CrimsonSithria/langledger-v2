{{/*
Expand the name of the chart.
*/}}
{{- define "langledger.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Create a default fully qualified app name.
*/}}
{{- define "langledger.fullname" -}}
{{- if .Values.fullnameOverride }}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- $name := default .Chart.Name .Values.nameOverride }}
{{- if contains $name .Release.Name }}
{{- .Release.Name | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" }}
{{- end }}
{{- end }}
{{- end }}

{{/*
Chart name and version label.
*/}}
{{- define "langledger.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Common labels
*/}}
{{- define "langledger.labels" -}}
helm.sh/chart: {{ include "langledger.chart" . }}
{{ include "langledger.selectorLabels" . }}
{{- if .Chart.AppVersion }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
{{- end }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/part-of: langledger
{{- end }}

{{/*
Selector labels
*/}}
{{- define "langledger.selectorLabels" -}}
app.kubernetes.io/name: {{ include "langledger.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{/*
Ingester-specific labels
*/}}
{{- define "langledger.ingester.labels" -}}
{{ include "langledger.labels" . }}
app.kubernetes.io/component: ingester
{{- end }}

{{- define "langledger.ingester.selectorLabels" -}}
{{ include "langledger.selectorLabels" . }}
app.kubernetes.io/component: ingester
{{- end }}

{{/*
Auditor-portal labels
*/}}
{{- define "langledger.auditorPortal.labels" -}}
{{ include "langledger.labels" . }}
app.kubernetes.io/component: auditor-portal
{{- end }}

{{- define "langledger.auditorPortal.selectorLabels" -}}
{{ include "langledger.selectorLabels" . }}
app.kubernetes.io/component: auditor-portal
{{- end }}

{{/*
Ingester image reference (respects appVersion fallback).
*/}}
{{- define "langledger.ingester.image" -}}
{{- $tag := .Values.ingester.image.tag | default .Chart.AppVersion -}}
{{- printf "%s:%s" .Values.ingester.image.repository $tag -}}
{{- end }}

{{/*
Auditor-portal image reference.
*/}}
{{- define "langledger.auditorPortal.image" -}}
{{- $tag := .Values.auditorPortal.image.tag | default .Chart.AppVersion -}}
{{- printf "%s:%s" .Values.auditorPortal.image.repository $tag -}}
{{- end }}
