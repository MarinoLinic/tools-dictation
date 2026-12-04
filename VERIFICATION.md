# Verification

## Windows desktop

- The Qt workspace uses the single-column transcript layout with a separate Recovery window. A native synthetic replay registered a Windows hotkey, started and stopped recording, and showed the completed transcript in the editor. It verified that the audio and raw text were saved. The test used a fake provider.
- The recording indicator shows about 1.8 seconds of recent microphone levels. Reduced motion uses a stationary level indicator and compact mode keeps the timer and Stop button. Light and dark themes were checked at 100%, 150%, and 200% Windows scaling. The five-second synthetic meter clip fully decoded.
- A window property-store regression verified the shared app icon on an owned Windows window. A pinned taskbar icon can retain its previous image in Explorer after the app changes its icon.
- A fresh hidden helper exercised real Windows hotkey registration and message delivery. The fixture posts messages to its own listener using an alternate hotkey. It uses no microphone or external destination and does not stand in for a Windows reboot test.

## Recovery and insertion

- An accelerated two-hour fixture produced 230,400,000 bytes of PCM and retained its SHA-256 through processing and restore. A simulated failure in part 7 produced a resume from part 7, and replay with all parts present made zero provider requests. The edited transcript pasted exactly into an owned editor.
- Coverage includes abrupt capture exit, partial native audio frames, storage errors, checkpoint validation, incomplete and protected backups, cached retry, and explicit Recycle Bin placement for eligible selections. The suite uses fictional backups.
- Native insertion tests used owned scratch fields with synthetic text. They checked destination identity, preservation of a newly selected field, clipboard restoration, and the absence of Return-key events. Individual applications can impose their own field or context limits.
- The previous full Windows suite passed 239 tests after the Qt restoration. The later layout and meter revision passed 56 focused tests and a native replay. These fixtures use synthetic input and do not measure uninterrupted physical microphone capture.

Use the [QA commands](AI_USAGE.md#qa) to rerun the suites or reproduce the visuals. Keep real recordings, transcripts, stored settings and credentials outside Git.
