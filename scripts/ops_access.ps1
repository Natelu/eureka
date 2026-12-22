# Connect only to the Alpha namespace. Never print credentials or write them to a file.
param([ValidateSet('open','password','review')][string]$Action = 'open')
$ErrorActionPreference = 'Stop'
$target = @('--context','kubernetes-admin@kubernetes','-n','alpha-eureka-dev')
if ($Action -eq 'open') {
    Write-Host 'http://127.0.0.1:18081/admin/  (eureka-ops)'
    kubectl @target port-forward --address=127.0.0.1 svc/alpha-eureka-v2-api 18081:8080
} else {
    $value = kubectl @target get secret alpha-eureka-ops-login -o "jsonpath={.data.$Action}"
    if ($LASTEXITCODE -ne 0 -or !$value) {throw 'Alpha login secret unavailable'}
    Set-Clipboard -Value ([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($value)))
    Write-Host 'Copied to clipboard. Paste locally, then clear the clipboard.'
}
