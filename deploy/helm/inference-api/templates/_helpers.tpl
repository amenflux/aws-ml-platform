{{- define "inference-api.name" -}}
{{- .Chart.Name -}}
{{- end -}}

{{- define "inference-api.labels" -}}
app.kubernetes.io/name: {{ include "inference-api.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/part-of: aws-ml-platform
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version }}
{{- end -}}

{{- define "inference-api.selectorLabels" -}}
app.kubernetes.io/name: {{ include "inference-api.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{/* An image reference from an {repository, tag} map. Tags are commit SHAs. */}}
{{- define "inference-api.image" -}}
{{- printf "%s:%s" (required "image repository is required" .repository) (required "image tag (the commit SHA) is required" .tag) -}}
{{- end -}}
