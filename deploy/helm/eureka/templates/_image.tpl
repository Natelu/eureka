{{- define "eureka.imagePlacement" -}}
{{- if .Values.image.preloadedNode -}}
nodeSelector:
  kubernetes.io/hostname: {{ .Values.image.preloadedNode | quote }}
{{- else if .Values.image.pullSecretName -}}
imagePullSecrets:
  - name: {{ .Values.image.pullSecretName | quote }}
{{- end -}}
{{- end -}}
