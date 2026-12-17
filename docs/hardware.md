# Audio devices and interruption

Doppio uses the macOS default input and output. Check **System Settings → Sound** before listening. Doppio does not change the defaults, the volume or the mute switch. The microphone stays off until you request it. **Settings → General → Speak** controls playback independently.

## Check the route

Build or install the current checkout app under `.build/Doppio.app`. The following command checks permission and device state without opening the microphone or calling providers.

```sh
.venv/bin/python -m benchmark.hardware --status
```

In a private room, with explicit permission to use the microphone, choose the check you need.

| Check | What runs |
|---|---|
| `make mic-meter` | Opens the default microphone and counts samples locally for five seconds. |
| `make hardware` | Requests one synthesized phrase from the configured TTS service and measures simultaneous microphone input and playback locally. |
| `.venv/bin/python -m benchmark.hardware --monitor path/to/clip.wav` | Plays a local 1 to 10 second, 24 kHz mono PCM16 WAV with the microphone open. |

These checks discard microphone samples. The monitor can measure mixer output. Only a listener can confirm what reached the speakers or headphones. For a provider-only check, `make speech` uses generated input and never opens a device.

## Check a spoken interruption

1. Obtain consent and use a private room. During a normal voice session, speech goes to your configured services. Use a harmless document and keep unrelated windows closed.
2. Enable **Speak**, click the microphone and ask for an explanation long enough to interrupt.
3. While Doppio speaks, give a different instruction. Check that audio stops, the replacement request appears in **Settings → General → Recognized speech**, and the visible result reflects the new request. A stop alone does not verify recognition of the correction.
4. Pause and check that capture and playback have ended. Record timing and outcome only.

## Troubleshooting

- **No samples** · Check macOS microphone permission for the actual app bundle and check the input meter in System Settings.
- **Samples but silence** · Verify input selection, hardware mute and gain. A connected device can deliver silent buffers.
- **Playback changes when the mic opens** · Test the same short local sample with and without the microphone. Reconnect a Bluetooth headset if the profile switch stalls. Check both default devices again before resuming.
- **Unexpected pause** · A route change stops the active session. Resume after confirming the new devices. The [turn and playback guide](turns.md#device-startup-and-verification) describes startup recovery.
