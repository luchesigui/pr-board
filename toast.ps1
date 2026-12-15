param([string]$Title, [string]$Body, [string]$Open = '')
# Reminder-scenario toast: stays on screen until dismissed. The first (WinRT) toast did arrive; balloons vanish too fast.
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null
function X([string]$s) { [System.Security.SecurityElement]::Escape($s) }
$lines = ($Body -split "`n" | ForEach-Object { "<text>$(X $_)</text>" } | Select-Object -First 2) -join ''
$open = if ($Open) { "<action content='Open board' activationType='protocol' arguments='$(X $Open)'/>" } else { '' }
$xml = @"
<toast scenario='reminder' launch='$(X $Open)' activationType='protocol'>
  <visual><binding template='ToastGeneric'><text>$(X $Title)</text>$lines</binding></visual>
  <actions>$open<action content='Dismiss' arguments='dismiss' activationType='system'/></actions>
  <audio src='ms-winsoundevent:Notification.Reminder'/>
</toast>
"@
$doc = New-Object Windows.Data.Xml.Dom.XmlDocument
$doc.LoadXml($xml)
$appId = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($appId).Show([Windows.UI.Notifications.ToastNotification]::new($doc))
