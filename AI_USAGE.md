# AI use and continuation

Run from the Dictation repository root. Read README.md and AGENTS.md before maintenance.

## Operate

Open desktop Dictation. Focus a draft, Ctrl+Alt+Space, speak, press again. Automatic insertion is the default for all transcript lengths. Over1,200characters uses one guarded Ctrl+V with temporary clipboard backup/restoration. Check the destination and click Done. The same shortcut handles optional AI cleanup. Settings selects transcription model, editing model/effort/prompt, microphone, recording limit and preview-hide timeout.

The default and maximum recording limit is 120 minutes (10, 30, 60, or 120). Existing saved limits remain selected. The same configured shortcut stops capture. Cancel retains audio/text; Dismiss/hide/timeout removes only the view. Recovery restores work and exports WAV; startup never uploads or inserts it.

Desktop/Start menu shortcuts target Dictation.exe, built locally by scripts/build_launcher.ps1 from scripts/Dictation.cs using the Windows Framework compiler. scripts/install_shortcuts.ps1 backs up and refreshes the Desktop, grouped Desktop, and Start menu shortcuts with Marino.ToolsDictation app identity. Setup updates the existing Dictation pin when it already targets this launcher. The pin and the window relaunch property both reference the shared `assets/dictation.ico`. dictation/shell.py sets the process/window identity and relaunch/icon/display properties. Pin through the running app's taskbar button. The launcher reopens the existing single instance. Its --background argument starts quietly, and does not show an existing instance. Setup rebuilds after relocation and refreshes the per-user Startup/Dictation.lnk, so the helper is available after Windows sign-in without manual opening. This never starts microphone capture, uploads or recovered-text insertion. Windows Settings > Apps > Startup can disable it. Setup.cmd -NoStartup skips registration without removing an existing shortcut. scripts/install_startup.ps1 refreshes only startup; its optional -StartupDirectory is for isolated shortcut QA.

Window properties must be applied on the owned deferred timer after Qt's showEvent. Applying them inside showEvent produced empty properties on the final running HWND. Initialize the calling thread's COM apartment explicitly, and clear properties before closing. Check the running process/window, shortcut identity and embedded icon. Offscreen Qt HWNDs are synthetic and cannot validate Windows property stores. The shell regression uses one hidden native Windows widget.

All new recordings follow the latest supported editable external field while recording/processing. Keep the last target during noneditable/own-window focus changes. Recheck current identity at result time. Pending insertion may follow the next selected editable field until the preview timeout. Recheck identity before injecting, disarm before the first attempt, and never replay an interrupted insertion. Copy, edits, Cancel, Dismiss, timeout, settings changes and restored/retried work disarm pending insertion. Record starts without reusing an old destination and follows subsequent field selection. The focus monitor must emit again after visiting our own controls even when returning to the same external RuntimeId.

dictation/paste.py snapshots previous clipboard MIME data and typed images/URLs/colors with a64MB bound. It tags temporary speech to exclude Windows history/cloud synchronization, sends one guarded Ctrl+V and restores after2seconds only while its private token still owns the clipboard. New user copies take precedence. Back-to-back pastes retain the original backup. Restore retries are bounded, retaining the old clipboard in memory if locked. Quit waits for a transfer and refuses to discard a blocked restore. An OLE-pointer-only backup failed the synthetic same-process restore test and was discarded before deployment. Never revert to that approach. Paste acceptance has uncertain text progress and must never expose Copy rest or replay automatically.

Appearance in General supports System/Light/Dark, with full palettes and Windows captions. System changes apply only in System mode. Theme changes preserve active work. Never repeatedly reset QApplication's style or parent a global caption filter to a disposable main window.

The recording indicator is draggable by its label/background, stays above other windows without activation, and repairs unexpected hiding/minimization at500ms intervals while recording. −/+ toggles compact/expanded controls; compact retains Stop. Position is session-local, not a persisted preference. Transparent native corners and painted backgrounds replace CSS-only rounding. Its16ms active-only timer smooths the existing100ms audio measurements; no microphone, fsync or focus-polling cadence changed. A transient native visibility error is retried without stopping audio. Windows secure desktops/fullscreen exclusive windows may still cover it. Stop/Cancel ends its timer. If the installed process is recording, leave it running and report that Quit/reopen after capture/processing is required to load code changes.

AI cleanup offers independent Light edit and Shape into a post profiles. Main selector chooses the active mode; Settings edits each profile's model, effort and prompt separately. Light defaults Luna/None (preserve older user settings), Post Sol6.1/Medium. Off means no automatic editing requests, including when switching modes. Apply edit explicitly reprocesses saved raw text with the selected profile, without retranscribing. Light uses resumable12K-character parts; Post uses one complete context up to120Kcharacters. Oversized Post fails safely with full raw preserved; do not stitch separate posts. Cache identity includes mode/model/effort/prompt; legacy Light caches remain reusable. Cleanup cannot publish or submit.

Real backups: %LOCALAPPDATA%/Marino/Dictation/recovery. Inspect metadata/filenames only unless reading the content is necessary for the user's request; recordings may contain private material. Never copy real backups into Git, chat, tests or memory. Read README for provider retention and storage boundaries.

The main window keeps the editable transcript in view. **Recovery** opens the separate Saved dictations window before metadata loading completes. Its All, Unfinished, and Done views share one metadata snapshot, with selection restored by record ID when present. Use Refresh to rescan. Only a deliberate Restore or Copy reads text. A selection change fades the detail label briefly when Windows animation effects are enabled. The 100 ms native event poll refreshes controls on events, recorder drain changes, or the slower credential/file availability check.

## Startup troubleshooting

A shortcut existing, or a background launch that finds an already running helper, does not verify a fresh startup. Check the shortcut target/arguments and Windows Startup approval, then verify a fresh process only after confirming the installed helper is idle. Preserve unfinished recovery and leave recording/processing untouched. A full reboot is a separate check; do not claim one from launching the shortcut manually.

`scripts/verify_background.py OUTPUT` runs a fresh hidden native Qt instance with isolated config/recovery, a temporary available alternate shortcut and mocked recording/API/credential services. It posts WM_HOTKEY only to its own listener and verifies native registration, Windows-to-Qt queue dispatch, hidden controls and cleanup. It sends no keyboard input or target text and has a process-exit watchdog. The full test suite runs this registration regression automatically. Before replacing an installed build, also run the end-to-end fixture:

```powershell
.\.venv\Scripts\python.exe -X utf8 scripts/verify_background.py <review-folder> --recording-flow
```

The second check sends two hotkey messages only to its own Windows listener. The real application starts and stops a synthetic capture, verifies the bottom-centered indicator, meter, timer, compact Stop, and hide recovery, then saves audio and a fake transcript. Keep OUTPUT under the tools-dictation project-review folder. Run the recording fixture on a separate desktop when possible. If the test desktop has no Explorer tray, substitute only the tray notification call in the fixture and verify tray startup separately in the normal desktop session.

`SingleInstance.acquire()` reports ownership only. The caller chooses whether to signal Show; automatic Show inside acquire breaks quiet duplicate/background launches. The native named-object regression must exercise real acquisition, not mock this implementation away. If the production shortcut remains silent, inspect its native listener and hotkey readiness; a collision probe alone does not establish which app owns a shortcut or prove capture works.

## Commands

Use .venv/Scripts/python.exe after Setup.cmd; py -3.12 dictate.py delegates to it.

- dictate.py opens/reopens the single instance; --background starts hidden and leaves an existing instance hidden/unchanged. Dictation.exe accepts the same --background switch for Windows Startup.
- --check reports version, credential presence, model/preferences and recovery summary without keys, prompt text, microphone capture or transcript content.
- --quit signals only this helper. Verify it is idle before maintenance restart, including the actual Python runtime child of the venv launcher; don't match only pythonw.exe and miss pythonw3.12.exe.
- `--transcribe-file PATH --model gpt-transcribe --terms "Domain names"` accepts local audio or video. It returns one UTF-8 JSON result and sends the first audio track through the existing OpenAI API, using its stored credential and credits. Non-WAV files and range requests use FFmpeg on PATH. Use `--start SECONDS --duration SECONDS` for a segment within one request (about 13 minutes decoded). It does not use GUI cleanup, recording, or insertion. See README for examples.
- --recovery-dir PATH isolates GUI recovery when needed; --config-dir PATH otherwise puts QA recovery in that folder/recovery.

Keys belong in Windows Credential Manager through the masked app dialog or the host's private secret-delivery mechanism. --import-key-file imports a privately supplied file without logging content. Never print/read a key into model context or change unrelated auth.

## Data-loss invariants

The recorder flushes each returned PCM buffer before acknowledging it. A torn write stops capture and prevents later buffers from being appended to that prefix. The original PCM file is retained. The pipeline reads bounded parts, saves each successful transcript before continuing, and stores full raw text before editing. A complete checksum-verified stage from an interrupted rename is promoted on retry. Light editing has resumable part checkpoints; whole-context Post has a separate saved result. No automatic paid retries or fallback providers. A lost connection cannot undo remote billing.

UI errors retain full text/audio. Short insertion is guarded Unicode, never Enter/automatic submission. Accepted input events are approximate progress, not proof the target committed text. Unknown/partial progress blocks replay. Copy rest is explicit only when progress is certain; edits invalidate the offset. Copy remains available on disk failure. Done marks a record complete. Uncertain delivery remains protected until you resolve it.

Rolling backups in General default to 10 eligible recordings (10, 15, 20, or Keep all). An eligible recording has a usable, complete saved transcript without uncertain progress, or has been marked Done. Active, failed, interrupted, incomplete, and uncertain work stays outside the cap. Recovery supports Ctrl+A within the current filter, then Delete or Recycle selected. Protected open and active IDs stay in place. The Windows Shell recycler vetoes non-recycle transfers and requires an actual Recycle Bin receipt. Capture checks free space before it opens the microphone. Two hours of PCM uses 230.4 MB. The separate Clean completed action asks for confirmation. Windows manages Recycle Bin quota and emptying.

## QA

Always pass an isolated config/recovery folder to DictationApp. The default root is real user data. Routine QA never opens the microphone or injects into coding apps.

```powershell
$review = Join-Path ([System.IO.Path]::GetTempPath()) "dictation-review-$([guid]::NewGuid())"
New-Item -ItemType Directory -Path $review | Out-Null
$env:QT_QPA_PLATFORM = 'offscreen'
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s tests -v
.\.venv\Scripts\python.exe scripts/recovery_review.py "$review\recovery"
.\.venv\Scripts\python.exe scripts/theme_review.py "$review\theme"
.\.venv\Scripts\python.exe scripts/verify_hour.py "$review\hour"
Remove-Item Env:QT_QPA_PLATFORM
.\.venv\Scripts\python.exe scripts/focus_review.py "$review\focus"
.\.venv\Scripts\python.exe scripts/indicator_review.py "$review\indicator" --scale 2
.\.venv\Scripts\python.exe scripts/indicator_review.py "$review\indicator-native" --native
.\.venv\Scripts\python.exe -m compileall -q dictate.py dictation scripts tests
git diff --check
```

Review the script before running; it uses actual owned Qt widgets with synthetic saved records, offscreen Segoe fonts, mocked native services and no API credential access. It imports tools-screen only for recording/FFmpeg. Main content scrolls on short displays. Inspect the video/frames and100/150/200% layouts, including partial insertion, restore, expanded model/effort selection and completed confirmation. Close owned recorders/windows after capture.

Audio tests include abrupt process exit after accelerated15min synthetic PCM,10min capture, device/disk failures and native-buffer draining. Pipeline tests cover long audio and editing, cached retry from a new store, model/terms/prompt isolation, cancellations and raw recovery. UI tests include a fresh hidden Qt process restoring partial input without replay.

The hour script uses one115.2MB synthetic fixture, fake APIs and an offscreen virtual clipboard/owned editor. It does not use API credits or the OS clipboard. A separate live synthetic one-hour API run is retained in review evidence. Neither guarantees physical microphone health or a destination's own context limits. Do not repeatedly generate heavy fixtures without a new reason.

Update README/AGENTS/VERIFICATION, source+installed dictation-tools skill and the review bundle before handoff. Older smoke_ui/cleanup_review scripts are historical fixtures; recovery_review.py is current. Preserve source, user backups and existing sessions.

focus_review.py briefly activates two owned Qt scratch fields and this helper's isolated controls. It uses actual UIA identities and native insertion, with synthetic text and mocked microphone/API services. Windows background-activation restrictions require UIA SetFocus on the owned fields. It records only the scratch window's Qt-rendered content and restores the original foreground window. Announce this interactive QA before running it. It never targets a user chat.

indicator_review.py defaults to offscreen Light/Dark and expanded/compact PNGs with synthetic capture and isolated recovery. It loads Windows Segoe fonts for the offscreen backend. --native briefly activates/closes an owned synthetic image viewer, checks actual desktop stacking (WindowFromPoint), ownerless/visible native state and focus preservation, drags/compacts/themes the actual indicator and records a bounded owned backdrop region at60fps. An outer30-second watchdog owns and stops its process tree on a hang; its Stop/Cancel controls also exit the fixture. It restores the prior foreground window and stops owned capture. It never reads credentials, opens the mic, sends text or calls the API. Use a new output folder each time; inspect its verification.json, PNGs and recording. A visible native flag alone is insufficient evidence that the indicator is on top.
