param([switch]$RawJson)

$ErrorActionPreference = 'Stop'
Add-Type -Path (Join-Path $PSScriptRoot 'RecycleBackups.cs')
$count = 0
if ($RawJson) { [Console]::InputEncoding = [Text.UTF8Encoding]::new($false) }
$encodedPlan = [Console]::In.ReadToEnd()
if (!$RawJson) { $encodedPlan = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($encodedPlan)) }
$backupPlan = $encodedPlan | ConvertFrom-Json
$backupRoot = [IO.Path]::GetFullPath((Resolve-Path -LiteralPath $backupPlan.root).ProviderPath).TrimEnd([IO.Path]::DirectorySeparatorChar)
$doneStates = @('completed','inserted','copied','discarded','resolved')
$savedStates = @('ready','awaiting_confirmation','saved','transcribed','cleaned')
if ($backupPlan.mode -notin @('completed','rolling','selected','rust-reviewed','rust-selected')) { throw 'Unknown recycle mode.' }
function Test-EligibleBackup($backupTarget) {
    if ($backupPlan.mode -eq 'selected') { return $true }
    if ($backupPlan.mode -in @('rust-reviewed','rust-selected')) {
        $audio = Get-Item -LiteralPath (Join-Path $backupTarget 'audio.pcm')
        if ($audio.PSIsContainer -or ($audio.Attributes -band [IO.FileAttributes]::ReparsePoint)) { return $false }
        if ($backupPlan.mode -eq 'rust-selected') { return $true }
        $marker = Get-Item -LiteralPath (Join-Path $backupTarget 'reviewed') -ErrorAction SilentlyContinue
        return $marker -and !$marker.PSIsContainer -and !($marker.Attributes -band [IO.FileAttributes]::ReparsePoint)
    }
    $backupMetadata = Get-Content -LiteralPath (Join-Path $backupTarget 'metadata.json') -Raw | ConvertFrom-Json
    if ($backupMetadata.schema -ne 1) { return $false }
    if ($doneStates -contains $backupMetadata.state) { return $true }
    if ($backupPlan.mode -eq 'completed' -or $savedStates -notcontains $backupMetadata.state) { return $false }
    if ($backupMetadata.progress_uncertain -or $backupMetadata.insertion_uncertain -or $backupMetadata.partial_insertion -or $backupMetadata.cleanup_failed -or $backupMetadata.draft_edited -or $backupMetadata.source_text_kind -eq 'draft') { return $false }
    if ($backupMetadata.total_parts -gt 0 -and $backupMetadata.completed_parts -lt $backupMetadata.total_parts) { return $false }
    $texts = @{}
    foreach ($name in @('raw.txt', 'cleaned.txt', 'draft.txt')) {
        $textItem = Get-Item -LiteralPath (Join-Path $backupTarget $name) -ErrorAction SilentlyContinue
        if (!$textItem) { continue }
        if ($textItem.PSIsContainer -or ($textItem.Attributes -band [IO.FileAttributes]::ReparsePoint)) { return $false }
        if ($textItem.Length -gt 0) { $texts[$name] = $textItem.FullName }
    }
    $draft = $texts['draft.txt']
    $texts.Remove('draft.txt')
    if (!$draft) { return $texts.Count -gt 0 }
    $draftHash = (Get-FileHash -LiteralPath $draft).Hash
    foreach ($source in $texts.Values) {
        if ((Get-FileHash -LiteralPath $source).Hash -eq $draftHash) { return $true }
    }
    return $false
}
try {
    $checked = @()
    foreach ($backupPath in $backupPlan.paths) {
        $backupItem = Get-Item -LiteralPath $backupPath -Force
        $backupTarget = [IO.Path]::GetFullPath($backupItem.FullName)
        if (!$backupItem.PSIsContainer -or ($backupItem.Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw 'Unexpected backup folder type.' }
        if (![String]::Equals([IO.Directory]::GetParent($backupTarget).FullName.TrimEnd([IO.Path]::DirectorySeparatorChar), $backupRoot, [StringComparison]::OrdinalIgnoreCase)) { throw 'Backup is outside the recovery folder.' }
        if (Test-EligibleBackup $backupTarget) { $checked += $backupItem }
    }
    foreach ($backupItem in $checked) {
        $fresh = Get-Item -LiteralPath $backupItem.FullName -Force
        if (!$fresh.PSIsContainer -or ($fresh.Attributes -band [IO.FileAttributes]::ReparsePoint) -or $fresh.CreationTimeUtc -ne $backupItem.CreationTimeUtc) { throw 'A selected backup changed.' }
        if (Test-EligibleBackup $fresh.FullName) {
            [DictationRecycleBackups]::SendToRecycleBin($fresh.FullName)
            $count++
        }
    }
} finally {
    [Console]::WriteLine($count)
}
