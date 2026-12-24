{{- define "costlens.name" -}}costlens-collector{{- end -}}
{{- define "costlens.labels" -}}
app.kubernetes.io/name: costlens-collector
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
{{- end -}}
