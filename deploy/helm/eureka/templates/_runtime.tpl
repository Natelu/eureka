{{- define "eureka.installationEnv" -}}
{{- $secret := required "installationSecretName is required for DingTalk workloads" .Values.installationSecretName -}}
{{- range $key := list "DINGTALK_TENANT_ID" "DINGTALK_INSTALLATION_ID" "DINGTALK_ROBOT_CODE" "DINGTALK_CLIENT_ID" "DINGTALK_CLIENT_SECRET" "DATABASE_URL" }}
- name: {{ $key }}
  valueFrom:
    secretKeyRef:
      name: {{ $secret | quote }}
      key: {{ $key }}
{{- end }}
{{- end -}}
