# Run in an ADMIN PowerShell on the HOST (and on clients for discovery UDP 24802).
$port = 24801
New-NetFirewallRule -DisplayName "MouseShare TCP" -Direction Inbound -Protocol TCP -LocalPort $port -Action Allow -Profile Private,Domain
New-NetFirewallRule -DisplayName "MouseShare UDP" -Direction Inbound -Protocol UDP -LocalPort $port -Action Allow -Profile Private,Domain
New-NetFirewallRule -DisplayName "MouseShare Discovery" -Direction Inbound -Protocol UDP -LocalPort 24802 -Action Allow -Profile Private,Domain
Write-Host "Rules added (Private/Domain networks only). Make sure your LAN is set to 'Private' in Windows."
