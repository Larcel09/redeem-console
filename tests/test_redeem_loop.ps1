$ErrorActionPreference = 'Stop'

$repoRoot = Split-Path -Parent $PSScriptRoot
$scriptPath = Join-Path $repoRoot 'redeem_loop.ps1'

$hadLogBefore = Test-Path -LiteralPath (Join-Path $repoRoot 'redeem_loop.log')
try {
    . $scriptPath -cn 'TEST'
} catch {
    Write-Host ("FAIL dot-source: {0}" -f $_.Exception.Message)
    if (-not $hadLogBefore) {
        Remove-Item -LiteralPath (Join-Path $repoRoot 'redeem_loop.log') -Force -ErrorAction SilentlyContinue
    }
    exit 1
}

$failures = 0

function Assert-True([bool]$cond, [string]$msg) {
    if (-not $cond) {
        throw "Assertion failed: $msg"
    }
}

function Assert-Equal($actual, $expected, [string]$msg) {
    if ($actual -ne $expected) {
        throw "Assertion failed ($msg): expected '$expected', got '$actual'"
    }
}

function Invoke-Test([string]$name, [scriptblock]$body) {
    try {
        & $body
        Write-Host "PASS $name"
    } catch {
        $script:failures++
        Write-Host ("FAIL {0}: {1}" -f $name, $_.Exception.Message)
    }
}

Invoke-Test 'test_classify_membertoken_invalid_json_hresult' {
    $since = [datetime]::ParseExact('2026/12/03 01:10:00', 'yyyy/MM/dd HH:mm:ss', [System.Globalization.CultureInfo]::InvariantCulture)
    $lines = @(
        '[2026/12/03 01:10:06.913 <1>] <Start:175> MemberToken :Invalid JSON string. (Exception from HRESULT: 0x83750007) @'
    )
    $got = Classify-AsusApiLines $lines $since
    Assert-Equal $got 'MemberToken non-JSON/rate-limit (0x83750007)' 'MemberToken 0x83750007'
}

Invoke-Test 'test_classify_membertoken_missing_json_field_hresult' {
    $since = [datetime]::ParseExact('2026/12/01 13:11:25', 'yyyy/MM/dd HH:mm:ss', [System.Globalization.CultureInfo]::InvariantCulture)
    $lines = @(
        '[2026/12/01 13:11:29.846 <1>] <Start:175> MemberToken :JSON value not found. (Exception from HRESULT: 0x83750009) @'
    )
    $got = Classify-AsusApiLines $lines $since
    Assert-Equal $got 'MemberToken missing JSON field (0x83750009)' 'MemberToken 0x83750009'
}

Invoke-Test 'test_classify_commonredeem_invalid_json_without_membertoken' {
    $since = [datetime]::ParseExact('2026/12/03 00:26:45', 'yyyy/MM/dd HH:mm:ss', [System.Globalization.CultureInfo]::InvariantCulture)
    $lines = @(
        '[2026/12/03 00:26:49.920 <1>] <Start:242> CommonRedeem :Invalid JSON string. (Exception from HRESULT: 0x83750007) @'
    )
    $got = Classify-AsusApiLines $lines $since
    Assert-Equal $got 'CommonRedeem backend non-JSON (0x83750007)' 'CommonRedeem 0x83750007'
}

Invoke-Test 'test_classify_commonredeem_transport_error' {
    $since = [datetime]::ParseExact('2026/12/02 12:00:00', 'yyyy/MM/dd HH:mm:ss', [System.Globalization.CultureInfo]::InvariantCulture)
    $lines = @(
        '[2026/12/02 12:00:05.000 <1>] <Start:242> CommonRedeem :An error occurred while sending the request. @'
    )
    $got = Classify-AsusApiLines $lines $since
    Assert-Equal $got 'CommonRedeem backend/network error' 'CommonRedeem transport error'
    Assert-True (Test-IsBackendFailure $got 'failed: Redemption failed') 'Test-IsBackendFailure true for transport error'
    Assert-True (-not (Test-IsBackendFailure '' 'failed: Invalid redemption code')) 'Test-IsBackendFailure false for non-backend error'
}

Invoke-Test 'test_recent_api_hint_reads_past_30_lines' {
    $tmpDir = Join-Path ([IO.Path]::GetTempPath()) ("asus_api_test_{0}" -f ([guid]::NewGuid().ToString('N')))
    New-Item -ItemType Directory -Path $tmpDir -Force | Out-Null
    try {
        $since = [datetime]::ParseExact('2026/12/03 01:10:00', 'yyyy/MM/dd HH:mm:ss', [System.Globalization.CultureInfo]::InvariantCulture)
        $logFile = Join-Path $tmpDir 'AsusApi_20261203.log'
        $content = New-Object System.Collections.Generic.List[string]
        $content.Add('[2026/12/03 01:10:06.913 <1>] <Start:175> MemberToken :Invalid JSON string. (Exception from HRESULT: 0x83750007) @')
        for ($i = 1; $i -le 45; $i++) {
            if ($i -le 12) {
                $content.Add(("   at System.Runtime.CompilerServices.TaskAwaiter.ThrowForNonSuccess(Task task) line {0}" -f $i))
            } else {
                $content.Add(("[2026/12/03 01:10:07.{0:D3} <1>] <Cache> GetCache entry #{0} @" -f $i))
            }
        }
        [IO.File]::WriteAllLines($logFile, $content, (New-Object System.Text.UTF8Encoding $false))
        $got = Get-RecentApiHint -since $since -logDir $tmpDir
        Assert-Equal $got 'MemberToken non-JSON/rate-limit (0x83750007)' 'tail > 30 lines finds MemberToken 0x83750007'
    } finally {
        Remove-Item -LiteralPath $tmpDir -Recurse -Force -ErrorAction SilentlyContinue
    }
}

Invoke-Test 'test_backoff_engages_on_first_membertoken_rate_limit' {
    Assert-Equal $maxBackoff 30.0 'default maxBackoff is 30.0s'

    $b0 = Get-BackoffMs -sleepMs 3000 -maxBackoffMs 30000 -consecFail 0 -apiHint 'MemberToken non-JSON/rate-limit (0x83750007)' -jitterRatio 0
    Assert-Equal $b0 3000 'consecFail 0 uses base sleepMs'

    $b1 = Get-BackoffMs -sleepMs 3000 -maxBackoffMs 30000 -consecFail 1 -apiHint 'MemberToken non-JSON/rate-limit (0x83750007)' -jitterRatio 0
    Assert-True ($b1 -ge 5000) ("consecFail 1 backoff should be >= 5000ms, got $b1")

    $b2 = Get-BackoffMs -sleepMs 3000 -maxBackoffMs 30000 -consecFail 2 -apiHint 'MemberToken non-JSON/rate-limit (0x83750007)' -jitterRatio 0
    Assert-True ($b2 -gt $b1) ("consecFail 2 ($b2) should exceed consecFail 1 ($b1)")

    $b4 = Get-BackoffMs -sleepMs 3000 -maxBackoffMs 30000 -consecFail 4 -apiHint 'MemberToken non-JSON/rate-limit (0x83750007)' -jitterRatio 0
    Assert-Equal $b4 30000 'consecFail 4 caps at maxBackoffMs 30000'
}

Invoke-Test 'test_stop_file_race_preserves_fresh_stop_flag' {
    $tmpDir = Join-Path ([IO.Path]::GetTempPath()) ("stop_race_test_{0}" -f ([guid]::NewGuid().ToString('N')))
    New-Item -ItemType Directory -Path $tmpDir -Force | Out-Null
    try {
        $stopPath = Join-Path $tmpDir 'redeem.stop'
        $nowUtc = [datetime]::UtcNow
        [IO.File]::WriteAllText($stopPath, 'stop', (New-Object System.Text.UTF8Encoding $false))
        (Get-Item -LiteralPath $stopPath).LastWriteTimeUtc = $nowUtc

        $removedFresh = Clear-StaleStopFile -path $stopPath -processStartUtc ($nowUtc.AddSeconds(-0.2))
        Assert-Equal $removedFresh $false 'fresh stop file returns $false'
        Assert-True (Test-Path -LiteralPath $stopPath) 'fresh stop file is preserved'

        (Get-Item -LiteralPath $stopPath).LastWriteTimeUtc = $nowUtc.AddSeconds(-5)
        $removedStale = Clear-StaleStopFile -path $stopPath -processStartUtc $nowUtc
        Assert-Equal $removedStale $true 'stale stop file returns $true'
        Assert-True (-not (Test-Path -LiteralPath $stopPath)) 'stale stop file is removed'
    } finally {
        Remove-Item -LiteralPath $tmpDir -Recurse -Force -ErrorAction SilentlyContinue
    }
}

Invoke-Test 'test_single_instance_mutex_blocks_second_worker' {
    $tmpDir = Join-Path ([IO.Path]::GetTempPath()) ("mutex_worker_test_{0}" -f ([guid]::NewGuid().ToString('N')))
    New-Item -ItemType Directory -Path $tmpDir -Force | Out-Null
    $tmpScript = Join-Path $tmpDir 'redeem_loop.ps1'
    Copy-Item -LiteralPath $scriptPath -Destination $tmpScript -Force
    $utf8NoBomLocal = New-Object System.Text.UTF8Encoding $false
    [IO.File]::WriteAllText((Join-Path $tmpDir 'daemon_config.json'), '{"sn":"TESTSN000000001","model":"TESTMODEL","cn":"OTHER"}', $utf8NoBomLocal)
    $pidPath = Join-Path $tmpDir 'redeem.pid'
    $stopPath = Join-Path $tmpDir 'redeem.stop'
    [IO.File]::WriteAllText($pidPath, '999999', $utf8NoBomLocal)
    [IO.File]::WriteAllText($stopPath, 'stop', $utf8NoBomLocal)
    (Get-Item -LiteralPath $stopPath).LastWriteTimeUtc = [datetime]::UtcNow.AddSeconds(-10)

    $mtx = New-Object System.Threading.Mutex($false, 'Local\MyASUS_Redeem_Worker')
    $acquired = $false
    try {
        try {
            $acquired = $mtx.WaitOne(0)
        } catch [System.Threading.AbandonedMutexException] {
            $acquired = $true
        }
        Assert-True $acquired 'test process must acquire Local\MyASUS_Redeem_Worker'

        $psi = New-Object System.Diagnostics.ProcessStartInfo
        $psi.FileName = 'powershell.exe'
        $psi.Arguments = ('-NoProfile -ExecutionPolicy Bypass -File "{0}" -cn ABCD -maxAttempts 1' -f $tmpScript)
        $psi.UseShellExecute = $false
        $psi.CreateNoWindow = $true
        $psi.RedirectStandardOutput = $true
        $psi.RedirectStandardError = $true

        $proc = [System.Diagnostics.Process]::Start($psi)
        try {
            $stdoutTask = $proc.StandardOutput.ReadToEndAsync()
            $stderrTask = $proc.StandardError.ReadToEndAsync()
            $exited = $proc.WaitForExit(10000)
            if (-not $exited) {
                try { $proc.Kill() } catch {}
                throw 'second worker did not exit within 10s'
            }
            $proc.WaitForExit()
            $stdout = $stdoutTask.Result
            $stderr = $stderrTask.Result
            Assert-Equal $proc.ExitCode 2 ("second worker should exit 2; stdout=$stdout stderr=$stderr")
            Assert-Equal ([IO.File]::ReadAllText($pidPath).Trim()) '999999' 'blocked worker must preserve active redeem.pid'
            Assert-True (Test-Path -LiteralPath $stopPath) 'blocked worker must preserve active redeem.stop'
        } finally {
            $proc.Dispose()
        }
    } finally {
        if ($acquired) {
            try { $mtx.ReleaseMutex() } catch {}
        }
        if ($mtx) {
            try { $mtx.Dispose() } catch {}
        }
        Remove-Item -LiteralPath $tmpDir -Recurse -Force -ErrorAction SilentlyContinue
    }
}

Invoke-Test 'test_window_lookup_skips_zero_handles_and_uses_uwp_fallback' {
    $seen = New-Object System.Collections.ArrayList
    $fromHandle = {
        param($h)
        [void]$seen.Add($h)
        if ($h -eq [IntPtr]::Zero) { throw 'hwnd cannot be IntPtr.Zero or null.' }
        return "WIN_$h"
    }
    $fallback = { return 'UWP_MYASUS_WIN' }
    $got = Get-MyAsusWindowFromCandidates -handles @([IntPtr]::Zero, [IntPtr]::Zero) -fromHandle $fromHandle -fallbackWindow $fallback
    Assert-Equal $got 'UWP_MYASUS_WIN' 'zero handles should fall back to UWP root window lookup'
    Assert-Equal $seen.Count 0 'FromHandle must never be invoked with IntPtr.Zero'
}

Invoke-Test 'test_window_lookup_picks_first_nonzero_handle' {
    $seen = New-Object System.Collections.ArrayList
    $fromHandle = {
        param($h)
        [void]$seen.Add($h)
        if ($h -eq [IntPtr]::Zero) { throw 'hwnd cannot be IntPtr.Zero or null.' }
        return "WIN_$h"
    }
    $fallback = { return 'SHOULD_NOT_USE_FALLBACK' }
    $got = Get-MyAsusWindowFromCandidates -handles @([IntPtr]::Zero, [IntPtr]12345) -fromHandle $fromHandle -fallbackWindow $fallback
    Assert-Equal $got 'WIN_12345' 'should select first non-zero window handle'
    Assert-Equal $seen.Count 1 'FromHandle should only be called once for the non-zero handle'
}

Invoke-Test 'test_window_lookup_returns_null_when_all_zero_and_no_fallback' {
    $fromHandle = {
        param($h)
        if ($h -eq [IntPtr]::Zero) { throw 'hwnd cannot be IntPtr.Zero or null.' }
        return "WIN_$h"
    }
    $got = Get-MyAsusWindowFromCandidates -handles @([IntPtr]::Zero) -fromHandle $fromHandle -fallbackWindow { $null }
    Assert-True ($null -eq $got) 'should return null cleanly when minimized/hidden without throwing'
}

Invoke-Test 'test_get_myasus_window_does_not_throw_on_zero_mainwindowhandle' {
    function Get-Process {
        param($Name, $ErrorAction)
        return [PSCustomObject]@{ Id = 12272; MainWindowHandle = [IntPtr]::Zero }
    }
    $threw = $false
    try {
        $null = Get-MyAsusWindow
    } catch {
        $threw = $true
    }
    Assert-True (-not $threw) 'Get-MyAsusWindow must not throw when AsusMyASUS MainWindowHandle is IntPtr.Zero'
}

Invoke-Test 'test_window_lookup_runs_ordered_fallbacks_pid_then_enum_then_name' {
    $fromHandle = {
        param($h)
        if ($h -eq [IntPtr]::Zero) { throw 'hwnd cannot be IntPtr.Zero or null.' }
        return "WIN_$h"
    }
    $gotPid = Get-MyAsusWindowFromCandidates -handles @([IntPtr]::Zero) -fromHandle $fromHandle -fallbackLookups @(
        { return 'PID_MATCH_WIN' },
        { return 'NAME_MATCH_WIN' }
    )
    Assert-Equal $gotPid 'PID_MATCH_WIN' 'first matching fallback (PID) should win'

    $gotSecond = Get-MyAsusWindowFromCandidates -handles @([IntPtr]::Zero) -fromHandle $fromHandle -fallbackLookups @(
        { return $null },
        { return 'ENUM_WINDOWS_MATCH' },
        { return 'NAME_MATCH_WIN' }
    )
    Assert-Equal $gotSecond 'ENUM_WINDOWS_MATCH' 'second fallback (EnumWindows) should run when first returns null'
}

Invoke-Test 'test_failure_dialog_text_refreshes_on_stale_initial_names' {
    $calls = [ref]0
    $stale = @('Customer Support', 'User Center Selected', 'Settings')
    $refresh = {
        $calls.Value++
        if ($calls.Value -eq 1) {
            return @('Customer Support', 'User Center Selected', 'Settings', 'Confirm')
        }
        return @(
            'Customer Support',
            'User Center Selected',
            'Settings',
            'Redemption failed',
            "Can't redeem. Please provide the below error message and report this issue in MyASUS Feedback hub.",
            'Error message:',
            'Check number error',
            'Confirm'
        )
    }
    $got = Get-FailureDialogText -initialNames $stale -refreshNames $refresh -selectedName 'Google AI Pro Plan' -maxRetries 3 -retryDelayMs 1
    Assert-Equal $calls.Value 2 'should retry refresh until dialog error text appears'
    Assert-True ($got -match 'Redemption failed') ("expected Redemption failed in '$got'")
    Assert-True ($got -match 'Check number error') ("expected Check number error in '$got'")
    Assert-True ($got -notmatch 'Customer Support|Confirm') ("must not leak sidebar or Confirm button into '$got'")
}

Invoke-Test 'test_failure_dialog_text_uses_initial_names_without_refresh_when_already_present' {
    $calls = [ref]0
    $initial = @(
        'Redemption failed',
        "Can't redeem. Error message: We're experiencing an issue on the backend. Please try again later.",
        'Confirm'
    )
    $refresh = {
        $calls.Value++
        return @('SHOULD_NOT_BE_CALLED')
    }
    $got = Get-FailureDialogText -initialNames $initial -refreshNames $refresh -retryDelayMs 1
    Assert-Equal $calls.Value 0 'must not refresh when initial names already contain dialog error text'
    Assert-True ($got -match 'Redemption failed' -and $got -match 'backend') ("unexpected text '$got'")
}

Invoke-Test 'test_failure_dialog_text_fallback_ignores_sidebar_and_confirm' {
    $names = @('Customer Support', 'User Center Selected', 'Settings', 'Google AI Pro Plan', 'Unexpected promo notice', 'Confirm')
    $got = Get-FailureDialogText -initialNames $names -selectedName 'Google AI Pro Plan' -maxRetries 0
    Assert-Equal $got 'Unexpected promo notice' 'fallback should exclude sidebar chrome, Confirm, and selected coupon name'
}

Invoke-Test 'test_fatal_redeem_error_matches_check_number_and_permanent_rejections' {
    Assert-True (Test-IsFatalRedeemError "failed: Redemption failed | Can't redeem. | Error message: | Check number error") 'Check number error must be fatal'
    Assert-True (Test-IsFatalRedeemError 'failed: Redemption failed | Invalid check number') 'Invalid check number must be fatal'
    Assert-True (Test-IsFatalRedeemError 'failed: This coupon has already been redeemed') 'already been redeemed must be fatal'
    Assert-True (Test-IsFatalRedeemError 'failed: Coupon has expired') 'expired coupon must be fatal'
    Assert-True (Test-IsFatalRedeemError 'failed: Promotion has ended') 'ended promotion must be fatal'
}

Invoke-Test 'test_fatal_redeem_error_ignores_retryable_backend_and_transient_errors' {
    Assert-True (-not (Test-IsFatalRedeemError "failed: Redemption failed | Error message: We're experiencing an issue on the backend. Please try again later.")) 'backend error must stay retryable'
    Assert-True (-not (Test-IsFatalRedeemError "failed: We are verifying this device's eligibility. Try redeeming again in 24 hours.")) '24h eligibility message is not matched as check-number fatal'
    Assert-True (-not (Test-IsFatalRedeemError 'timeout')) 'timeout must stay retryable'
    Assert-True (-not (Test-IsFatalRedeemError '')) 'empty result must not be fatal'
}

if ($failures -gt 0) {
    Write-Host ("FAILED: {0} test(s)" -f $failures)
    exit 1
}
Write-Host 'ALL 18 TESTS PASSED'
exit 0
