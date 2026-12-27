# Speech output

## Speaker presets

The batch speech adapter posts to `/v1/audio/speech`. For servers with named presets, use the deployed model ID and these settings under `tts`. Leave the ASR language on `auto`.

```yaml
wire: batch
voice: Katerina
mandarin_voice: Cherry
language: auto
```

Doppio chooses a speaker once per reply, before breaking the text into phrases. The primary voice handles English. Explicit Chinese or automatic text with Han characters and no kana or Hangul selects the Mandarin voice. Clear **Mandarin voice** in the model editor or set `mandarin_voice: null` for one speaker. Names are server-specific. A server without these presets needs its own voice names or an authorized reference. Restart Doppio after manual file edits.

## Optional reference audio

For a server that requires voice conditioning, set `reference_wav` to a mono PCM16 WAV of at most 20 seconds and `reference_text` to its transcript. An optional `mandarin_reference` mapping has its own `reference_wav` and `reference_text`. Use absolute paths in a standalone installation.

The reference takes precedence over a named speaker. Doppio sends its contents and transcript to the configured TTS endpoint with each phrase. Use only authorized audio. Keep the files and transcript outside source control. If your server supports presets, omit the reference fields entirely.

## Timing and audio format

The [batch client](../doppio/batch.py) expects a complete 24 kHz mono PCM16 WAV. It checks the format, trims excessive leading quiet and prefetches the next phrase during playback. A partial transfer or transient server failure can trigger a single retry of an unplayed phrase. The deadline is shared across attempts. By default [selective interruption](turns.md#selective-interruption) holds new audio during the decision. A replacement request cancels synthesis and invalidates queued speech.

Use `make probe` to check the four configured endpoints. Use `make speech` for a TTS-to-ASR loopback with FFmpeg installed. Both can incur charges. Neither opens the microphone. The [device checks](hardware.md) help distinguish a server issue from a hardware route issue.

For [Qwen3 streaming speech](models.md#qwen3-streaming-apis) or [ElevenLabs](models.md#elevenlabs), choose the matching provider and voice in **Settings → Models → Speech synthesis**. The raw PCM streaming adapter cannot play a WAV header as samples.
