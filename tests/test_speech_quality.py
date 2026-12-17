import math
import shutil
import unittest
from array import array
from unittest.mock import MagicMock

from benchmark.audio import RATE, encode_wav, resample
from benchmark.prepare_voice import words
from doppio.batch import (
    clip,
    phrases,
    soften_edges,
    speak,
    trim_leading_quiet,
    voice_for_reply,
)
from doppio.config import Synthesis, VoiceReference


class SpeechQuality(unittest.IsolatedAsyncioTestCase):
    def test_batch_transport_uses_only_configured_http_services(self):
        for invalid in (
            {"transport": "system", "wire": "vllm"},
            {"transport": "system", "api_key": "not-a-credential"},
            {"transport": "unknown"},
            {"transport": "system", "base_url": "https://example.com/v1"},
        ):
            with self.assertRaises(ValueError):
                Synthesis.model_validate(
                    dict(model="Base", base_url="http://localhost", wire="batch") | invalid
                )
        local = Synthesis(model="Base", base_url="http://localhost", wire="batch", transport="system")
        self.assertEqual(local.url("audio/speech"), "http://localhost/v1/audio/speech")

    def test_reply_preset_matches_language_without_mutating_defaults(self):
        default = Synthesis(model="Base", base_url="http://127.0.0.1", wire="batch")
        self.assertEqual(voice_for_reply(default, "Hello").voice, "Katerina")
        selected = voice_for_reply(default, "你好")
        self.assertEqual((selected.voice, selected.language), ("Cherry", "Chinese"))
        self.assertEqual((default.voice, default.language), ("Katerina", "auto"))
        one = default.model_copy(update={"mandarin_voice": None})
        self.assertIs(voice_for_reply(one, "你好"), one)

    def test_opt_in_language_specific_conditioning(self):
        default = Synthesis(model="Base", base_url="http://127.0.0.1", wire="batch")
        primary = default.model_copy(update={"reference_wav": "primary.wav"})
        self.assertIs(voice_for_reply(primary, "你好"), primary)
        ref = VoiceReference(reference_wav="cn.wav", reference_text="你好")
        cfg = default.model_copy(update={"mandarin_reference": ref})
        self.assertIs(voice_for_reply(cfg, "Hello"), cfg)
        self.assertIs(voice_for_reply(cfg, "何ですか"), cfg)
        self.assertIs(voice_for_reply(cfg, "한글 漢字"), cfg)
        selected = voice_for_reply(cfg, "请打开 Doppio。")
        self.assertEqual(selected.language, "Chinese")
        self.assertEqual(selected.reference_text, ref.reference_text)
        self.assertEqual(selected.reference_wav, ref.reference_wav)
        self.assertEqual(cfg.language, "auto")
        explicit = cfg.model_copy(update={"language": "English"})
        self.assertIs(voice_for_reply(explicit, "你好"), explicit)
        self.assertNotEqual(words("你好"), words("您好"))
        self.assertEqual(words("你好。"), words("你 好"))

    def test_boundaries(self):
        sentence = (
            "Let's keep the middle of this sentence together so the listener can follow the explanation."
        )
        self.assertEqual(list(phrases(sentence + " Here we go!")), [sentence, "Here we go!"])
        self.assertEqual(list(phrases("先看屏幕。然后打开文件！")), ["先看屏幕。", "然后打开文件！"])
        chunks = list(phrases(sentence * 3))
        self.assertTrue(all(len(x) <= 160 and x for x in chunks))

    def test_shorter_first_clause_never_discards_a_correction(self):
        for first, rest in (
            (
                "The current document is open,",
                "but the last update is still pending and needs to be checked in the editor.",
            ),
            ("已经选中了当前段落，", "不过当前格式还没有核实，请先检查选中的文字，然后再继续。"),
        ):
            pieces = list(phrases(first + " " + rest))
            self.assertEqual(pieces[0], first)
            self.assertEqual(" ".join(pieces[1:]), rest)

    def test_pre_roll_preserves_quiet_speech_and_unknown_audio(self):
        silence = bytes(240 * 2 * 40)
        soft = array("h", [25] * 240).tobytes()
        voice = array("h", [2400] * 2400).tobytes()
        self.assertEqual(trim_leading_quiet(silence + soft + voice), bytes(7 * 480) + soft + voice)
        self.assertEqual(trim_leading_quiet(soft + voice), soft + voice)
        self.assertEqual(trim_leading_quiet(silence), silence)
        self.assertEqual(trim_leading_quiet(3 * silence + voice), 3 * silence + voice)

    def test_only_phrase_edges_are_tapered(self):
        pcm = array("h", [7000] * 3900).tobytes()
        tapered = array("h", soften_edges(pcm))
        self.assertEqual((tapered[0], tapered[-1]), (0, 0))
        self.assertEqual(tapered[96:-96].tobytes(), pcm[192:-192])

    @unittest.skipUnless(shutil.which("ffmpeg"), "requires ffmpeg")
    def test_anti_alias_before_downsampling(self):
        def convert(frequency):
            tone = array(
                "h", (round(13000 * math.sin(2 * math.pi * frequency * i / RATE)) for i in range(RATE))
            )
            raw = resample(tone.tobytes(), RATE, 16000)
            self.assertEqual(len(raw), 32000)
            return max(map(abs, array("h", raw)[256:-256]))

        self.assertLess(convert(10000), 16)
        self.assertGreater(convert(1000), 12500)

    async def test_reference_disables_preset(self):
        client = MagicMock()
        resp = client.post.return_value.__aenter__.return_value
        resp.status = 200

        async def chunks(n):
            yield encode_wav(bytes(1000))

        resp.content.iter_chunked = chunks
        cfg = Synthesis(
            model="Base", base_url="http://127.0.0.1", wire="batch", language="English", seed=42
        )
        ref = {"ref_audio": "data:audio/wav;base64,eA==", "ref_text": "Hello."}
        await clip(client, cfg, "Hi.", ref)
        body = client.post.call_args.kwargs["json"]
        self.assertNotIn("voice", body)
        self.assertEqual(body["ref_text"], "Hello.")
        self.assertEqual(body["seed"], 42)
        self.assertEqual(body["language"], "English")

    async def test_speaker_is_stable_across_phrases_and_resets_on_next_turn(self):
        client = MagicMock()
        resp = client.post.return_value.__aenter__.return_value
        resp.status = 200

        async def chunks(n):
            yield encode_wav(bytes(1000))

        resp.content.iter_chunked = chunks
        cfg = Synthesis(model="Base", base_url="http://localhost", wire="batch")
        pieces = [pcm async for pcm in speak(client, cfg, "Hello. 请坐。")]
        self.assertEqual(len(pieces), 2)
        self.assertEqual(
            [call.kwargs["json"]["voice"] for call in client.post.call_args_list],
            ["Cherry", "Cherry"],
        )
        replies = [pcm async for pcm in speak(client, cfg, "Hello.")]
        self.assertEqual(len(replies), 1)
        body = client.post.call_args.kwargs["json"]
        self.assertEqual(body["voice"], "Katerina")
        self.assertNotIn("ref_audio", body)
        self.assertNotIn("ref_text", body)
        self.assertEqual(client.post.call_count, 3)

    def test_custom_language_presets(self):
        cfg = Synthesis(
            model="Base",
            base_url="http://localhost",
            wire="batch",
            voice="Primary",
            mandarin_voice="Secondary",
        )
        self.assertEqual(voice_for_reply(cfg, "Speak English.").voice, "Primary")
        self.assertEqual(voice_for_reply(cfg, "请用中文。").voice, "Secondary")
        forced = cfg.model_copy(update={"language": "English"})
        self.assertEqual(voice_for_reply(forced, "请用中文。").voice, "Primary")
