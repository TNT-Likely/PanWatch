param([Parameter(Mandatory)][int]$LauncherId,
      [Parameter(Mandatory)][string]$Origin,
      [switch]$InspectOnly)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$result = [ordered]@{}

function Find-Visible($Candidate, [string]$Name, [string]$Type, [string]$AutomationId = '') {
  if (-not $Candidate) { return }
  $condition = [Windows.Automation.Condition]::TrueCondition
  if ($Type) {
    $controlType = [Windows.Automation.ControlType]::$Type
    $condition = [Windows.Automation.PropertyCondition]::new(
      [Windows.Automation.AutomationElement]::ControlTypeProperty, $controlType)
  }
  foreach ($entry in $Candidate.FindAll([Windows.Automation.TreeScope]::Descendants, $condition)) {
    try {
      if (-not $entry.Current.IsOffscreen -and
          ($entry.Current.Name -cmatch $Name -or ($AutomationId -and $entry.Current.AutomationId -ceq $AutomationId))) {
        return $entry
      }
    } catch [Windows.Automation.ElementNotAvailableException] {}
  }
}

try {
  $owner = Get-Process -Id $LauncherId
  $deadline = [DateTime]::UtcNow.AddSeconds(22)
  do {
    $owner.Refresh()
    if ($owner.HasExited) { break }
    $address = $null
    $submit = $null
    if ($owner.MainWindowHandle -ne 0 -and $owner.MainWindowTitle -match 'Workspace|\u5de5\u4f5c\u533a') {
      $tree = [Windows.Automation.AutomationElement]::FromHandle($owner.MainWindowHandle)
      $result.chooser_found = $true
      $result.retained_label = [bool](Find-Visible $tree '^(Your saved workspace needs PanWatch Full\. Your local data has been kept\.|\u6b64\u524d\u4fdd\u5b58\u7684\u5de5\u4f5c\u533a\u9700\u8981 PanWatch \u5b8c\u6574\u7248)' 'Text')
      $result.settings_write_error = [bool](Find-Visible $tree '^PanWatch could not save the workspace' 'Text')
      $result.remote_unavailable = [bool](Find-Visible $tree '^The remote PanWatch server is unavailable' 'Text')
      $result.form_starting = [bool](Find-Visible $tree '^Opening your workspace' 'Text')
      $address = Find-Visible $tree '^(PanWatch HTTPS address|remote-address|\u0050anWatch HTTPS \u5730\u5740)$' 'Edit' 'remote-address'
      $submit = Find-Visible $tree '^(Open workspace|\u6253\u5f00\u5de5\u4f5c\u533a)$' 'Button' 'continue'
      $result.address_found = $null -ne $address
      $result.submit_enabled = $null -ne $submit -and $submit.Current.IsEnabled
      if ($InspectOnly -or ($result.retained_label -and $address -and $result.submit_enabled)) { break }
    }
    Start-Sleep -Milliseconds 250
  } while ([DateTime]::UtcNow -lt $deadline)
  if (-not $InspectOnly -and $result.retained_label -and $address -and $result.submit_enabled) {
    $valuePattern = $address.GetCurrentPattern([Windows.Automation.ValuePattern]::Pattern)
    $result.value_pattern_writable = -not $valuePattern.Current.IsReadOnly
    if ($result.value_pattern_writable) {
      $address.SetFocus()
      $result.address_focused = $address.Current.HasKeyboardFocus
      $result.address_before_length = ([string]$valuePattern.Current.Value).Length
      $valuePattern.SetValue($Origin)
      $readbackDeadline = [DateTime]::UtcNow.AddSeconds(5)
      do {
        $current = Find-Visible $tree '^(PanWatch HTTPS address|remote-address|PanWatch HTTPS \u5730\u5740)$' 'Edit' 'remote-address'
        if ($current) {
          $currentPattern = $current.GetCurrentPattern([Windows.Automation.ValuePattern]::Pattern)
          $readback = [string]$currentPattern.Current.Value
          $result.address_after_length = $readback.Length
          $result.address_exact_readback = $readback -ceq $Origin
          $result.address_readback_is_loopback = $readback -cmatch '^https://127\.0\.0\.1:'
        }
        if ($result.address_exact_readback) { break }
        Start-Sleep -Milliseconds 120
      } while ([DateTime]::UtcNow -lt $readbackDeadline)
      if ($result.address_exact_readback) {
        $invoke = $submit.GetCurrentPattern([Windows.Automation.InvokePattern]::Pattern)
        $invoke.Invoke()
        $result.invoke_returned = $true
      }
    }
  }
} catch {
  $result.safe_exception = $_.Exception.GetType().Name
}
$result | ConvertTo-Json -Compress
