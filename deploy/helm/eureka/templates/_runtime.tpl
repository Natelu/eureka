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
