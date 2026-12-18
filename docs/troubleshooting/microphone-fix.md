# JARVIS Microphone Fix Guide

JARVIS diagnoses; it does not restart system services or close your apps.
The automated diagnostic that ran `sudo killall coreaudiod` was removed
(2026-12-18): Core Audio and the apps holding the microphone are yours.

## Browser Test Page

`frontend/public/microphone-test.html` (http://localhost:3000/microphone-test.html):
- tests browser compatibility;
- requests microphone permission;
- lists audio devices;
- tests speech recognition.

## Common Solutions

### "NotReadableError: Could not start audio source"

**Cause**: another application is using the microphone.

**Solutions**:
1. Close Zoom, Teams, Discord or Slack.
2. If the microphone stays stuck, restart Core Audio yourself: `sudo killall coreaudiod`.
3. Restart your browser.

### Browser Permission Issues

**Chrome**:
- Visit chrome://settings/content/microphone
- Remove and re-add localhost
- Select the default microphone

**Safari**:
- Safari → Settings → Websites → Microphone
- Set localhost to "Allow"

**Firefox**:
- Click the lock icon in the address bar
- Clear permissions and reload

### Quick Audio Test

```bash
brew install sox
sox -d test.wav trim 0 2
play test.wav
```

## Troubleshooting

1. **Activity Monitor**: look for apps that may hold the microphone, and quit them if you choose.
2. **Reset the browser**: quit it (Cmd+Q), clear site data for localhost, restart it.
3. **System reset**: restart the Mac, open the browser first, and test JARVIS straight away.

## Prevention

1. Close communication apps before using JARVIS.
2. Use Chrome or Edge for the best compatibility.
3. Don't use the microphone in several browser tabs.
4. Grant permission as soon as you are asked.
