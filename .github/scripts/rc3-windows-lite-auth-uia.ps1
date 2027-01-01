param([Parameter(Mandatory)][int]$LauncherId,
      [Parameter(Mandatory)][string]$Fixture)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$receipt = [ordered]@{}
$credentials = [IO.File]::ReadAllText($Fixture) | ConvertFrom-Json

function Find-Visible([string]$Name, [string]$Type, [string]$AutomationId = '') {
  $owner.Refresh()
  if ($owner.HasExited -or $owner.MainWindowHandle -eq 0) { return }
  $tree = [Windows.Automation.AutomationElement]::FromHandle($owner.MainWindowHandle)
  $condition = [Windows.Automation.Condition]::TrueCondition
  if ($Type) {
    $condition = [Windows.Automation.PropertyCondition]::new(
      [Windows.Automation.AutomationElement]::ControlTypeProperty, [Windows.Automation.ControlType]::$Type)
  }
  foreach ($entry in $tree.FindAll([Windows.Automation.TreeScope]::Descendants, $condition)) {
    try {
      if (-not $entry.Current.IsOffscreen -and
          ($entry.Current.Name -cmatch $Name -or ($AutomationId -and $entry.Current.AutomationId -ceq $AutomationId))) {
        return $entry
      }
    } catch [Windows.Automation.ElementNotAvailableException] {}
  }
}
function Wait-Control([string]$Name, [string]$Type, [string]$AutomationId = '', [int]$Seconds = 10) {
  $deadline = [DateTime]::UtcNow.AddSeconds($Seconds)
  do {
    $entry = Find-Visible $Name $Type $AutomationId
    if ($entry) { return $entry }
    Start-Sleep -Milliseconds 150
  } while ([DateTime]::UtcNow -lt $deadline -and -not $owner.HasExited)
}
function Activate($Element) {
  $Element.GetCurrentPattern([Windows.Automation.InvokePattern]::Pattern).Invoke()
}
function Fill-Verified([string]$Name, [string]$AutomationId, [string]$Value) {
  $element = Wait-Control $Name 'Edit' $AutomationId
  if (-not $element) { return $false }
  $element.SetFocus()
  $element.GetCurrentPattern([Windows.Automation.ValuePattern]::Pattern).SetValue($Value)
  $deadline = [DateTime]::UtcNow.AddSeconds(5)
  do {
    $fresh = Find-Visible $Name 'Edit' $AutomationId
    if ($fresh -and $fresh.GetCurrentPattern([Windows.Automation.ValuePattern]::Pattern).Current.Value -ceq $Value) {
      return $true
    }
    Start-Sleep -Milliseconds 120
  } while ([DateTime]::UtcNow -lt $deadline)
  return $false
}
function Matches([string]$Name, [string]$AutomationId, [string]$Value) {
  $control = Find-Visible $Name 'Edit' $AutomationId
  return ($null -ne $control -and $control.GetCurrentPattern([Windows.Automation.ValuePattern]::Pattern).Current.Value -ceq $Value)
}

try {
  $owner = Get-Process -Id $LauncherId
  $receipt.real_setup_heading = [bool](Wait-Control '^Secure your installation$' '' '' 18)
  if ($receipt.real_setup_heading) {
    $show = Wait-Control '^Show password$' 'Button'
    if ($show) { Activate $show }
    $receipt.visibility_toggled_for_synthetic_readback = [bool](Wait-Control '^Hide password$' 'Button')
    if ($receipt.visibility_toggled_for_synthetic_readback) {
      $receipt.username_matches = Fill-Verified '^(Username|login-username)$' 'login-username' $credentials.username
      $receipt.password_matches = Fill-Verified '^(Create password|login-password)$' 'login-password' $credentials.password
      $receipt.confirmation_matches = Fill-Verified '^(Confirm password|login-confirm-password)$' 'login-confirm-password' $credentials.password
      $receipt.all_inputs_match_before_submit = (Matches '^(Username|login-username)$' 'login-username' $credentials.username) -and
        (Matches '^(Create password|login-password)$' 'login-password' $credentials.password) -and
        (Matches '^(Confirm password|login-confirm-password)$' 'login-confirm-password' $credentials.password)
      $hide = Wait-Control '^Hide password$' 'Button'
      if ($hide) { Activate $hide }
      $receipt.password_visibility_restored = [bool](Wait-Control '^Show password$' 'Button')
      if ($receipt.all_inputs_match_before_submit -and $receipt.password_visibility_restored) {
        $submit = Wait-Control '^Save password and continue$' 'Button'
        $receipt.submit_enabled = $null -ne $submit -and $submit.Current.IsEnabled
        if ($receipt.submit_enabled) {
          Activate $submit
          $receipt.invoke_returned = $true
          $receipt.password_created_toast = [bool](Wait-Control '^Password created$' '' '' 7)
          $receipt.setup_form_remaining = [bool](Find-Visible '^Save password and continue$' 'Button')
          $receipt.password_mismatch_toast = [bool](Find-Visible '^The passwords do not match$' '')
          $receipt.password_too_short_toast = [bool](Find-Visible '^The password must be at least 6 characters$' '')
          $receipt.authenticated_navigation = [bool](Find-Visible '^(Portfolio|Watchlist|Getting started)$' 'Hyperlink')
        }
      }
    }
  }
} catch {
  $receipt.safe_exception = $_.Exception.GetType().Name
}
$receipt | ConvertTo-Json -Compress
