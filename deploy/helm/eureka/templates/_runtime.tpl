{{- define "eureka.installationEnv" -}}
{{- $secret := required "installationSecretName is required for DingTalk workloads" .Values.installationSecretName -}}
{{- range $key := list "DINGTALK_TENANT_ID" "DINGTALK_INSTALLATION_ID" "DINGTALK_ROBOT_CODE" "DINGTALK_CLIENT_ID" "DINGTALK_CLIENT_SECRET" }}
- name: {{ $key }}
  valueFrom:
    secretKeyRef:
      name: {{ $secret | quote }}
      key: {{ $key }}
{{- end }}
- name: DATABASE_URL
  valueFrom:
    secretKeyRef:
      name: {{ default $secret .Values.runtime.databaseSecretName | quote }}
      key: DATABASE_URL
{{- end -}}

{{- define "eureka.oauthSecrets" -}}
{{- $secret := required "oauth.secretName is required for the OAuth callback" .Values.oauth.secretName -}}
{{- range $key := list "DINGTALK_OAUTH_REDIRECT_URI" "EUREKA_CREDENTIAL_KEY" }}
- name: {{ $key }}
  valueFrom:
    secretKeyRef:
      name: {{ $secret | quote }}
      key: {{ $key }}
{{- end }}
- name: EUREKA_OAUTH_CALLBACK_PATH
  valueFrom:
    secretKeyRef:
      name: {{ $secret | quote }}
      key: EUREKA_OAUTH_CALLBACK_PATH
      optional: true
{{- end -}}

{{- define "eureka.todoMcpSecrets" -}}
{{- $secret := required "todoMcp.secretName is required when todoMcp.enabled is true" .Values.todoMcp.secretName -}}
- name: EUREKA_TODO_MCP_ENABLED
  value: "1"
{{- range $key := list "EUREKA_TODO_MCP_CLIENT_ID" "EUREKA_TODO_MCP_CLIENT_SECRET" "EUREKA_TODO_MCP_REDIRECT_URI" "EUREKA_TODO_MCP_CREDENTIAL_KEY" }}
- name: {{ $key }}
  valueFrom:
    secretKeyRef:
      name: {{ $secret | quote }}
      key: {{ $key }}
{{- end }}
{{- range $key := list "EUREKA_TODO_MCP_CALLBACK_PATH" "EUREKA_TODO_MCP_RESOURCE" "EUREKA_TODO_MCP_AUTHORIZE_URL" "EUREKA_TODO_MCP_TOKEN_URL" }}
- name: {{ $key }}
  valueFrom:
    secretKeyRef:
      name: {{ $secret | quote }}
      key: {{ $key }}
      optional: true
{{- end }}
{{- end -}}

{{- define "eureka.dwsMcpSecrets" -}}
{{- $secret := required "dwsMcp.secretName is required when dwsMcp.enabled is true" .Values.dwsMcp.secretName -}}
- name: EUREKA_DWS_MCP_ENABLED
  value: "1"
{{- if .Values.dwsMcp.groupSearchEnabled }}
- name: EUREKA_DWS_MCP_GROUP_SEARCH_ENABLED
  value: "1"
{{- end }}
{{- if .Values.dwsMcp.groupMessagesEnabled }}
- name: EUREKA_DWS_MCP_GROUP_MESSAGES_ENABLED
  value: "1"
{{- if .Values.dwsMcp.composedReadEnabled }}
- name: EUREKA_COMPOSED_READ_ENABLED
  value: "1"
{{- end }}
{{- if .Values.dwsMcp.evidenceComparisonEnabled }}
- name: EUREKA_EVIDENCE_COMPARISON_ENABLED
  value: "1"
{{- end }}
{{- if .Values.dwsMcp.groupSummaryModelEnabled }}
- name: EUREKA_GROUP_SUMMARY_MODEL_ENABLED
  value: "1"
{{- end }}
{{- end }}
{{- if .Values.dwsMcp.docSearchEnabled }}
- name: EUREKA_DWS_MCP_DOC_SEARCH_ENABLED
  value: "1"
{{- if .Values.dwsMcp.docSummaryEnabled }}
- name: EUREKA_DWS_MCP_DOC_SUMMARY_ENABLED
  value: "1"
{{- end }}
{{- end }}
{{- range $key := list "EUREKA_DWS_MCP_ADMISSION_URL" "EUREKA_DWS_MCP_CONTACT_URL" "EUREKA_DWS_MCP_TODO_URL" "EUREKA_DWS_MCP_CALENDAR_URL" "EUREKA_DWS_MCP_DOC_URL" "EUREKA_COMPOSED_GROUP_REF" }}
- name: {{ $key }}
  valueFrom:
    secretKeyRef:
      name: {{ $secret | quote }}
      key: {{ $key }}
      optional: true
{{- end }}
{{- end -}}

{{- define "eureka.opsCaptureEnv" -}}
{{- if .Values.opsAdmin.detailEnabled }}
- name: EUREKA_OPS_DETAIL_ENABLED
  value: "1"
{{- range $key := list "EUREKA_OPS_DETAIL_SCOPE" "EUREKA_OPS_PAYLOAD_KEY" }}
- name: {{ $key }}
  valueFrom:
    secretKeyRef:
      name: {{ required "missing collector secret" $.Values.opsAdmin.collectorSecretName | quote }}
      key: {{ $key }}
{{- end }}
{{- end }}
- name: EUREKA_OPS_CAPTURE_ENABLED
  value: "1"
{{- range $key := list "EUREKA_OPS_WRITE_DSN" "EUREKA_OPS_IDENTITY_KEY" }}
- name: {{ $key }}
  valueFrom:
    secretKeyRef:
      name: {{ required "opsAdmin.collectorSecretName is required for capture" $.Values.opsAdmin.collectorSecretName | quote }}
      key: {{ $key }}
{{- end }}
{{- with .Values.image.digest }}
- name: EUREKA_BUILD_SHA
  value: {{ . | quote }}
{{- end }}
{{- end -}}
