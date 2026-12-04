# Dictation

<img src="assets/dictation.svg" alt="" width="64" height="64">

Push-to-talk dictation for Windows text fields. Dictation saves audio locally as you speak and uses OpenAI API credits when you transcribe.

## Everyday use

1. Open **Dictation** from the desktop shortcut.
2. Focus your draft, press **Ctrl+Alt+Space**, speak, then press it again.
3. The transcript inserts automatically into your selected field. Check the text in your draft.
4. Click **Done** when you have checked the result.

The destination follows the latest supported editable field you select while recording or processing. Switching away keeps the last destination, and returning to it works. If text finishes while another control is focused, it waits for an editable field until the configured preview timeout (60seconds by default), then inserts once. Editing, Copy, Cancel, Dismiss, completion or timeout cancels pending insertion. Recovery and explicit retries use the preview. Starting with Record lets you select a destination during recording or when the transcript is ready.

Open the Desktop or Start menu **Dictation** shortcut, then right-click its microphone button on the taskbar and choose **Pin to taskbar**. The shortcuts target the local `Dictation.exe` launcher with an embedded icon. The window and shortcuts share a Windows app identity and a relaunch command pointing to that executable. A pinned click reopens the existing helper. Closing the window keeps the tray helper available.

The default and maximum recording limit is **120 minutes**. Settings offers 10, 30, 60, and 120 minutes. Existing saved limits remain selected. Reaching the limit stops capture and processes the saved audio. **The same configured shortcut starts and stops recording**. The Record and Stop buttons use the same automatic-insertion workflow. Neither submits your message.

**Cancel stops work and retains the backup.** Closing controls hides them to the tray. Quit closes only Dictation. T3/Codex can stay open. Windows sign-in starts Dictation quietly in the tray, so Ctrl+Alt+Space is available without opening it manually. This does not turn on the microphone, upload audio or insert recovered text. You can disable Dictation in Windows Settings > Apps > Startup.

The floating recording indicator stays above other windows and restores itself within about half a second if another window hides or minimizes it. Drag its recording label or background to move it; its position stays for the current app session. The **−** button switches to a compact indicator with the elapsed time and Stop; **+** expands it. Closing an image viewer or hiding the main controls does not intentionally dismiss active recording controls. Rounded corners are transparent in both themes. The right edge of the meter shows the current microphone level. Rounded bars trail left to show recent loudness. Reduced motion uses a stationary level meter. The display uses the existing capture measurements. Stop/Cancel shuts the animation down. The indicator deliberately stays visible during capture; use compact mode when it is in the way.

![Recording controls with the live level meter](docs/screenshots/recording-dark.png)

## Recovery and storage

Audio is saved while you speak, before transcription or insertion. Each received PCM buffer is flushed before capture moves on. Recovery retains complete samples after a torn write and leaves the original bytes unchanged. Raw transcripts, edited transcripts, user-edited previews and completed API parts are saved separately. New recordings, focus changes, preview dismissal, cancellation and restart do not remove these backups.

The main window shows your transcript. After you stop recording, the text appears there as soon as transcription finishes. Open **Recovery** for the separate Saved dictations window with dates, statuses, lengths, and sizes. Use **Unfinished** or **Done** to narrow the list and **Refresh** to rescan. Choose **Restore** to open a backup in the editor, **Copy text** to copy directly, or **Export audio** to save the WAV. Once restored, you can retry saved audio or **Apply edit** without retranscribing. Startup restores the latest unfinished item without recording, uploading or inserting it automatically. A process crash during insertion is treated as uncertain; it never triggers automatic replay.

Backups live under:

```text
%LOCALAPPDATA%/Marino/Dictation/recovery/
  <timestamp-id>/
    audio.pcm           original PCM16 audio (16 kHz mono for new recordings)
    metadata.json       status and progress; no keys/window titles
    raw.txt             original transcript
    cleaned.txt         edited transcript, when available
    draft.txt           current preview edits
    transcription/      successful audio-part checkpoints
    cleanup/            successful editing-part checkpoints
    revisions/          earlier source versions
```

Saved recordings with a capture format file keep their original sample rate and channels on export or retry. A ten-minute recording uses about 19.2 MB of audio. Recovery loads sizes in the background and shows total usage and unfinished items, with a 512 MB storage target warning. New capture checks free space for its selected maximum duration plus a reserve. Audio memory stays bounded; long recordings are processed in parts.

**Speech that still needs recovery never expires automatically.** This includes failed, interrupted, incomplete, and uncertain deliveries. Use Done to confirm you have checked the result.

**Settings → General → Rolling backups** keeps the last **10 eligible recordings** by default. Choose 10, 15, 20, or Keep all. Complete transcripts waiting for confirmation and backups you marked Done count toward the cap. Active, failed, interrupted, incomplete, and uncertain work is kept separately. Automatic cleanup runs when Dictation is idle and moves older eligible recordings to the Windows Recycle Bin.

In Recovery, use Ctrl+click or Shift+click to select several rows. **Ctrl+A** selects the current filtered view. Press **Delete** or choose **Recycle selected** to move the selection immediately. An open or active backup stays in Recovery. The separate **Clean completed…** action confirms before moving all explicitly completed items.

The Windows Shell must confirm a Recycle Bin item for each move. Dictation does not offer permanent deletion. Windows manages how long its Recycle Bin keeps items and how much storage it uses. Two hours of PCM audio uses 230.4 MB before transcripts and recovery checkpoints.

Files use normal Windows profile permissions and are not application-encrypted. Keep private speech out of Git. Clearing a preview is not secure memory erasure. The older memory-only builds did not create recovery files; this cannot reconstruct recordings they already discarded.

## Failures and long dictation

The former insertion failure could occur when Windows focus, modifiers or UI Automation changed. Its partial-error handler then erased the remaining preview. That handler is removed.

- Short insertion verifies the latest selected window/process/native-focus/UIA field immediately before and during insertion. Brief unavailable accessibility responses are retried. A field change during insertion stops the operation and retains the full backup.
- Insertion interruptions keep the full text and audio. A known safe prefix can expose **Copy rest** after you check the draft; uncertain progress requires Copy of the full text. No automatic full replay occurs.
- Text over1,200characters automatically transfers through one guarded Ctrl+V. The previous clipboard is restored after two seconds if the transfer still owns it. A new user Copy takes precedence. Text, HTML, URLs, images and custom MIME formats are backed up in memory, with a64MB backup limit. Clipboard-busy/oversized backup errors retain the full transcript for manual Copy. Windows history/cloud exclusion flags accompany temporary speech. The helper never presses Enter or submits a message.
- Audio uploads are split into at most180-second PCM WAV parts, below the API file limit. Each successful part is durable before the next request. Retry reuses completed parts for the same audio, model, and vocabulary. If a crash interrupts the last rename, retry can recover a verified staged response without repeating the request.
- Light editing uses at most12,000-character source parts. Post editing uses one complete-context request up to120,000characters; longer input retains the full original and asks for a smaller selection instead of producing disconnected post fragments. Modes have separate model/prompt/effort caches. Raw text is saved before editing begins.
- Network, quota, model, cleanup, device or disk errors retain the available source. Failed jobs have no automatic paid retry. If local saving fails, visible text can still be Copied; the app refuses to discard unsaved edits.
- Capture is constrained by hardware and storage: power loss, disk failure or audio still inside the microphone driver can lose unflushed sound. The app preserves successfully written buffers and exposes failures; it cannot guarantee every physical failure is lossless. Recognition can also omit or mishear words, so the original audio stays available.

## Light and dark appearance

Choose **Settings → General → Appearance → System, Light or Dark**. System follows Windows; explicit Light/Dark choices override it and persist. The complete palette covers the main window, preview, settings, Recovery, dropdowns, checkboxes, recording indicator and key dialog. Settings pages scroll on short displays while Save/Cancel stay visible. Theme changes preserve recordings and drafts.

![General settings in the light theme](docs/screenshots/settings-light.png)

## One-hour capacity

An exact 3,600-second synthetic recording was processed through the live API in 20 audio requests and seven editing requests. It retained 60,141 raw characters and 59,771 edited characters, including opening/final checkpoints. The full edited result restored and pasted exactly into an owned offscreen editor. The two-hour regression uses deterministic fake providers to verify exact saved audio, all 40 ordered parts, resuming after a forced failure, and the shared start/stop shortcut. Audio capture and processing stay bounded in memory.

These are synthetic tests, not an elapsed hour at a physical microphone. T3, Codex and other destinations can impose their own input/context limits. Version2.2 also automatically pasted72,500Unicode characters exactly into an owned native Qt field, with clipboard restoration. If a destination rejects a paste, the audio and transcripts remain saved for splitting or another destination. Test details are in VERIFICATION.md.

![Saved dictations with fictional metadata](docs/screenshots/saved-dictations.png)

![A fictional draft restored to the preview](docs/screenshots/saved-transcript.png)

## Models and cleanup

**AI cleanup** in the main window switches optional editing on/off with the same recording shortcut. Choose **Light edit** or **Shape into a post** beside it. Settings → AI cleanup has separate model, reasoning and editable instructions for each profile; switching profiles preserves both. Selecting a profile while cleanup is off does not call the API. To rework an existing saved transcript, choose a profile and click **Apply edit**; it uses the original transcript without retranscribing audio.

| Profile | Default | Purpose |
|---|---|---|
| Light edit | Luna / None; existing preferences preserved | Remove filler and repair wording while staying close to what was said. |
| Shape into a post | Sol6.1 / Medium | Lead with the central point, group ideas and rewrite rambling speech into natural paragraphs, preserving meaning and uncertainty. |

Presets: `gpt-6-luna`, `gpt-6.1-terra`, `gpt-6-sol`, `gpt-6.1-sol`, `gpt-6-astra`, plus a custom model ID. Reasoning choices are filtered by the preset's supported options, including None where supported, Low, Medium, High, Extra high, Max and Model default. Custom IDs additionally offer Minimal; support depends on the actual model/API project. There is no automatic model fallback. Luna/None remains the lightweight default; existing preferences are preserved.

Each profile has its own **Reset** default. Both prompts preserve facts, examples, uncertainty, negations, voice, language, names and numbers; Post allows stronger reordering and rewriting but forbids invented claims and automatic publishing. Instructions and transcript data are separate; no tools, chat history or agent memory are supplied. Cleanup adds text API requests using `store:false`. That disables Responses application-state storage, not every provider retention mechanism. Review important wording before sending.

Transcription model selection is separate in Settings → General. The default is `gpt-transcribe`; legacy choices and compatible custom JSON file-transcription IDs remain available. Legacy models have an announced26February2027shutdown. The file CLI returns raw text. The GUI recovery pipeline handles long saved microphone recordings.

Sources checked8November2026: [file transcription](https://developers.openai.com/api/docs/guides/speech-to-text), [models](https://developers.openai.com/api/docs/models), [reasoning](https://developers.openai.com/api/docs/guides/reasoning), [data controls](https://developers.openai.com/api/docs/guides/your-data).

## Setup

Requires installed Python3.12 and the Windows .NET Framework compiler. **Setup.cmd** installs pinned Qt/UI Automation packages into project-local `.venv`, builds the small `Dictation.exe` launcher with its embedded icon and refreshes Desktop/Dictation.lnk, Desktop/SHORTCUTS/Dictation.lnk and Start menu/Dictation.lnk with matching app identities. It also installs the current-user Startup/Dictation.lnk with `--background`. Rerun Setup after moving the repository to refresh every shortcut. `Setup.cmd -NoStartup` skips startup registration for an alternate installation; it does not disable an existing registration. To refresh only startup, run `powershell -NoProfile -ExecutionPolicy Bypass -File scripts/install_startup.ps1`. Inside the project folder, open **Dictation.exe**. The generated launcher stays local and is rebuilt from scripts/Dictation.cs. The Python runtime remains in .venv.

Use the masked **API key** dialog. The value is stored in Windows Credential Manager, never the repository, settings, recovery metadata or logs. A dashboard name such as Voice is just a label. Stopping uploads audio to OpenAI; optional cleanup uploads its transcript. Cancelling cannot revoke accepted remote work or billing.

## Maintenance and continuity

Startup checks include a fresh hidden helper, native hotkey registration and event delivery. `scripts/verify_background.py` runs this check in an isolated review folder with recording and API access mocked; it does not press keys or insert text. A manual startup-shortcut check does not verify a full Windows reboot. See AI_USAGE.md for the procedure.

```powershell
.\.venv\Scripts\python.exe dictate.py --check
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s tests -v
.\.venv\Scripts\python.exe dictate.py --quit
```

Version 2.2 uses the Qt desktop and WinMM recorder. It includes editable Light and Post profiles, System, Light, and Dark appearance, a 120-minute recording limit, and configurable rolling backups.

| Source | Purpose |
|---|---|
| dictate.py | Launcher, checks and file transcription CLI |
| scripts/Dictation.cs, build_launcher.ps1, install_shortcuts.ps1 | Native launcher build and Desktop/Start menu installation |
| scripts/install_startup.ps1 | Idempotent per-user sign-in startup registration |
| dictation/shell.py | Matching taskbar identities, icon and relaunch metadata |
| dictation/paste.py | Bounded temporary clipboard backup, paste and ownership-aware restoration |
| dictation/app.py | Qt controls, generations, saved-preview and insertion policy |
| dictation/indicator.py | Draggable recording controls, compact mode, transparent corners and active-only animation |
| dictation/audio.py | Durable WinMM capture and bounded PCM recovery |
| dictation/recovery.py | Atomic backup records, revisions and discovery |
| dictation/pipeline.py | Resumable transcription/editing parts |
| dictation/recovery_ui.py | Restore, export and explicit completed-only cleanup |
| dictation/retention.py | Idle rolling cleanup of older eligible backups |
| dictation/theme.py | Complete palettes, system preference and safe native captions |
| dictation/native.py, focus.py | Credentials, tray/hotkeys, strict field guards, Unicode input |
| dictation/api.py, cleanup.py | Bounded OpenAI requests; sanitized errors |
| tests/ | Crash, failure, retry and field-safety regressions |
| scripts/recovery_review.py | Current isolated visual review |
| scripts/indicator_review.py | Isolated indicator layout review; optional native viewer-close/visibility/focus recording |
| scripts/theme_review.py, verify_hour.py | Appearance review and accelerated hour regression |
| skills/dictation-tools/ | Maintained source of installed Codex skill |

See [AI_USAGE.md](AI_USAGE.md) for QA commands and [VERIFICATION.md](VERIFICATION.md) for the tested workflows. The app runs independently. Some review scripts use Screen Tools and FFmpeg to capture synthetic examples. Keep real backups in the local profile.

Pending feature work: none required for this repair. Future edits must preserve crash recovery and run the failure tests before handoff. Older smoke/cleanup review scripts remain historical visual fixtures; use recovery_review.py for the current confirmation and storage behavior.

## Transcribe a local file

```powershell
.\.venv\Scripts\python.exe -X utf8 dictate.py --transcribe-file "C:\Media\clip.mp4" --model gpt-transcribe
.\.venv\Scripts\python.exe -X utf8 dictate.py --transcribe-file "C:\Media\interview.m4a" --start 600 --duration 180
```

The file command sends audio to the OpenAI API and uses the configured API credits. Video and compressed audio require FFmpeg on PATH. FFmpeg extracts the first audio track and makes a mono 16 kHz WAV in memory. Ordinary PCM16 WAV files can use the existing direct upload. There is no saved intermediate. The command returns UTF-8 JSON, with `status` and `text` on success or `status` and `error` on failure. It handles one 25 MB request at a time, about 13 minutes of decoded audio. Use `--start` and `--duration` in seconds for longer files. It reports an oversize file instead of silently trimming it. There is no GUI cleanup, insertion or microphone capture.

## License

[MIT](LICENSE). The bundled [Ubuntu Light font](assets/Ubuntu-Light.ttf) uses the [Ubuntu Font License](assets/Ubuntu-font-license.txt).
