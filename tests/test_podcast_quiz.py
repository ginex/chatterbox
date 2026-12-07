import ast
import hashlib
import json
import re
import shutil
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

import podcast_manifest


APP_PATH = Path(__file__).resolve().parents[1] / "multilingual_app.py"


def load_audio_helpers():
    # Load the standalone app's helpers without launching Gradio or loading TTS models.
    tree = ast.parse(APP_PATH.read_text(encoding="utf-8"))
    constants = {
        "PODCAST_BLOCK_TAGS", "PODCAST_BLOCK_PATTERN", "SCRIPT_NAME_PATTERN",
        "PROCESSED_SCRIPTS_DIRNAME", "INTRO_TAGS", "PODCAST_MIX_VERSION",
        "FINAL_JINGLE_FILENAME", "MP3_BITRATE_KBPS", "VOICE_TARGET_DBFS",
    }
    functions = {
        "parse_podcast_blocks", "split_podcast_blocks", "podcast_block_filename",
        "podcast_background_filename", "podcast_transition_filename",
        "required_podcast_assets", "as_stereo", "loop_audio",
        "mix_voice_with_ducked_music", "mix_podcast_blocks",
        "synthesize_script", "generate_tts_audio", "list_script_files",
        "parse_script_name", "group_chapter_scripts", "read_script_file",
        "humanize_slug", "clean_title", "script_block_title", "move_to_processed",
        "load_json", "save_json",
    }
    nodes = []
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module == "podcast_manifest":
            nodes.append(node)
        elif isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id in constants for target in node.targets
        ):
            nodes.append(node)
        elif isinstance(node, ast.FunctionDef) and node.name in functions:
            node.decorator_list = []
            nodes.append(node)
    future = ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0)
    module = ast.fix_missing_locations(ast.Module(body=[future, *nodes], type_ignores=[]))
    namespace = {
        "re": re, "Path": Path, "hashlib": hashlib, "json": json,
        "shutil": shutil, "datetime": datetime, "timezone": timezone, "time": time,
        "tempfile": tempfile,
        "gr": SimpleNamespace(Error=ValueError, Progress=Mock, Warning=Mock(), update=Mock()),
    }
    exec(compile(module, str(APP_PATH), "exec"), namespace)
    return namespace


SCRIPT = """[NOMBRE_PODCAST] Podcast
[NOMBRE_CAPITULO] Chapter
[INTRO_CAPITULO] Introduction
[SECCION] Theory
[FINAL] Goodbye
[PREGUNTAS] Quiz introduction
[PREGUNTA_1] First question? A. One. B. Two.
[OPCION_CORRECTA_1] A
[RESPUESTA_1] Explanation one
[PREGUNTA_12] Another question? A) First. C) Third.
[OPCION_CORRECTA_12] C
[RESPUESTA_12] Explanation twelve
[CONTINUAR] Let us continue
[FIN_PREGUNTAS] The end
"""

SECTION_TITLE = "Bloque 2. \u00bfPor qu\u00e9 necesitamos esta fluidez?"
TITLED_SCRIPT = SCRIPT.replace(
    "[SECCION] Theory",
    f"[SECCION]\n\n[TITULO_SECCION]\n\n{SECTION_TITLE}\n\nTheory",
)

PHONETIC_SCRIPT = """[NOMBRE_PODCAST] [[GitHub|guitjab]]
[NOMBRE_CAPITULO] [[API|ei pi ai]]
[INTRO_CAPITULO] Introduction
[SECCION] First section
[SECCION] Using [[GitHub|guitjab]]
Theory with [[Skilljar|esquil yar]].
[FINAL] Goodbye
[PREGUNTAS] Quiz introduction
[PREGUNTA: 1 BLOQUE: 2 OPCION_CORRECTA: A]
Which [[GitHub|guitjab]] service?
A. [[GitHub|guitjab]] Actions.
B. [[Skilljar|esquil yar]].
[RESPUESTA_1] Use [[GitHub|guitjab]] Actions.
[PREGUNTA: 12 BLOQUE: 1 OPCION_CORRECTA: C]
Another [[API|ei pi ai]]?
A) First.
C) [[GitHub|guitjab]].
[RESPUESTA_12] Choose [[GitHub|guitjab]].
[CONTINUAR] Let us continue
[FIN_PREGUNTAS] The end
"""

TAGGED_OPTIONS_SCRIPT = PHONETIC_SCRIPT.replace(
    "A. [[GitHub|guitjab]] Actions.\nB. [[Skilljar|esquil yar]].",
    "[OPCION: A]\nOption A. [[GitHub|guitjab]] Actions.\n\n"
    "[OPCION: B]\nOption B. [[Skilljar|esquil yar]].\n\n"
    "[FIN_OPCIONES]\nR\u00e9ponds maintenant.",
).replace(
    "A) First.\nC) [[GitHub|guitjab]].",
    "[OPCION: A]\nOption A. First.\n\n"
    "[OPCION: C]\nOption C. [[GitHub|guitjab]].\n\n"
    "[FIN_OPCIONES]\nTu peux r\u00e9pondre.",
)


class PodcastQuizTests(unittest.TestCase):
    def setUp(self):
        self.app = load_audio_helpers()
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def test_parser_separates_quiz_and_preserves_legacy_theory(self):
        blocks = self.app["parse_podcast_blocks"](SCRIPT.lower())
        theory, quiz = self.app["split_podcast_blocks"](blocks)
        self.assertEqual(len(theory), 5)
        self.assertEqual(theory[-1]["text"], "goodbye")
        self.assertEqual(len(quiz), 9)
        self.assertEqual(quiz[2]["text"], "a")
        self.assertEqual(quiz[4]["tag"], "PREGUNTA_12")
        self.assertEqual(quiz[-2]["tag"], "CONTINUAR")
        self.assertEqual(quiz[-1]["tag"], "FIN_PREGUNTAS")
        legacy = self.app["parse_podcast_blocks"](SCRIPT.split("[PREGUNTAS]")[0])
        self.assertEqual(self.app["split_podcast_blocks"](legacy), (legacy, []))

    def test_chapter_number_has_expected_intro_transitions(self):
        script = SCRIPT.replace(
            "[NOMBRE_CAPITULO] Chapter",
            "[NUMERO_CAPITULO] Chapitre 2.\n[NOMBRE_CAPITULO] Architecture agentique",
        )
        blocks = self.app["parse_podcast_blocks"](script)
        theory, _ = self.app["split_podcast_blocks"](blocks)
        self.assertEqual(
            [(block["tag"], block["text"]) for block in theory[:3]],
            [
                ("NOMBRE_PODCAST", "Podcast"),
                ("NUMERO_CAPITULO", "Chapitre 2."),
                ("NOMBRE_CAPITULO", "Architecture agentique"),
            ],
        )
        transition = self.app["podcast_transition_filename"]
        self.assertEqual(transition(theory[0], theory[1]), "jingle1.wav")
        self.assertIsNone(transition(theory[1], theory[2]))
        self.assertEqual(transition(theory[2], theory[3]), "jingle2.wav")
        legacy = self.app["parse_podcast_blocks"](SCRIPT)
        self.assertEqual(transition(legacy[0], legacy[1]), "jingle1.wav")

    def test_ambiguous_quiz_layouts_raise_explicit_errors(self):
        for script in (
            "[SECCION] Theory [PREGUNTAS] Quiz",
            "[FINAL] Bye [PREGUNTA_1] One [PREGUNTA_1] Duplicate",
            "[FINAL] Bye [PREGUNTAS] Quiz [SECCION] More theory",
        ):
            with self.subTest(script=script), self.assertRaises(ValueError):
                self.app["split_podcast_blocks"](self.app["parse_podcast_blocks"](script))

    def test_section_title_is_metadata_not_speech_or_a_separate_block(self):
        blocks = self.app["parse_podcast_blocks"](TITLED_SCRIPT)
        self.assertEqual(len(blocks), len(self.app["parse_podcast_blocks"](SCRIPT)))
        self.assertEqual(blocks[3], {
            "tag": "SECCION", "occurrence": 1, "title": SECTION_TITLE, "text": "Theory",
        })
        blocks = self.app["parse_podcast_blocks"](
            "[seccion]\r\n[titulo_seccion]\r\n\r\nFirst title.\r\n\r\n"
            "FIRST SPOKEN LINE.\r\nMore speech.\r\n"
            "[SECCION] [TITULO_SECCION] Second title\nSecond speech",
        )
        self.assertEqual(blocks[0]["title"], "First title.")
        self.assertEqual(blocks[0]["text"], "FIRST SPOKEN LINE.\nMore speech.")
        self.assertEqual(blocks[1]["title"], "Second title")
        self.assertEqual(blocks[1]["occurrence"], 2)

    def test_invalid_section_title_metadata_raises_explicit_error(self):
        for script in (
            "[SECCION] [TITULO_SECCION]",
            "[SECCION] [TITULO_SECCION] Title only\n\n[FINAL] Bye",
            "[SECCION] Speech [TITULO_SECCION] Title\nMore speech",
            "[SECCION] [TITULO_SECCION] Title\n[TITULO_SECCION] Other\nSpeech",
            "[FINAL] [TITULO_SECCION] Title\nSpeech",
        ):
            with self.subTest(script=script), self.assertRaisesRegex(ValueError, "TITULO_SECCION"):
                self.app["parse_podcast_blocks"](script)

    def test_removed_quiz_tags_are_rejected_not_spoken(self):
        blocks = self.app["parse_podcast_blocks"](SCRIPT.replace(
            "[FIN_PREGUNTAS]", "[INCORRECTO] Obsolete [FIN_PREGUNTAS]",
        ))
        _, quiz = self.app["split_podcast_blocks"](blocks)
        with self.assertRaisesRegex(ValueError, "INCORRECTO"):
            podcast_manifest.quiz_metadata(quiz)

    def test_new_question_headers_and_phonetic_text_are_parsed(self):
        blocks = self.app["parse_podcast_blocks"](PHONETIC_SCRIPT)
        theory, quiz = self.app["split_podcast_blocks"](blocks)
        self.assertEqual(len(theory), 6)
        self.assertEqual(theory[4]["text"], "Using GitHub\nTheory with Skilljar.")
        self.assertEqual(theory[4]["tts_text"], "Using guitjab\nTheory with esquil yar.")
        question = podcast_manifest.quiz_metadata(quiz)[1]
        self.assertEqual(question, {
            "tag": "PREGUNTA_1", "question_number": 1, "block_order": 2,
            "correct_option": "A", "question": "Which GitHub service?",
            "explanation": "Use GitHub Actions.",
            "option_letters": [
                {"letter": "A", "text": "GitHub Actions."},
                {"letter": "B", "text": "Skilljar."},
            ],
        })

    def test_invalid_question_headers_raise_explicit_error(self):
        for header in (
            "[PREGUNTA: 0 BLOQUE: 1 OPCION_CORRECTA: A]",
            "[PREGUNTA: 1 BLOQUE: 0 OPCION_CORRECTA: A]",
            "[PREGUNTA: 1 BLOQUE: 2 OPCION_CORRECTA: AB]",
            "[PREGUNTA: 1 OPCION_CORRECTA: A]",
        ):
            with self.subTest(header=header), self.assertRaisesRegex(ValueError, "Cabecera"):
                self.app["parse_podcast_blocks"]("[FINAL] End " + header + " Question")

    def test_new_questions_require_valid_correct_option_and_matching_explanation(self):
        for script in (
            PHONETIC_SCRIPT.replace("OPCION_CORRECTA: A", "OPCION_CORRECTA: Z"),
            PHONETIC_SCRIPT.replace("[RESPUESTA_1]", "[RESPUESTA_2]"),
            PHONETIC_SCRIPT.replace("[RESPUESTA_1]", "[OPCION_CORRECTA_1] A [RESPUESTA_1]"),
            PHONETIC_SCRIPT.replace("Which [[GitHub|guitjab]] service?", ""),
            PHONETIC_SCRIPT.replace("B. [[Skilljar|esquil yar]].", "B. "),
        ):
            _, quiz = self.app["split_podcast_blocks"](self.app["parse_podcast_blocks"](script))
            with self.subTest(script=script), self.assertRaises(ValueError):
                podcast_manifest.quiz_metadata(quiz)

    def test_explicit_option_tags_keep_prompt_out_of_question_and_options(self):
        _, quiz = self.app["split_podcast_blocks"](self.app["parse_podcast_blocks"](TAGGED_OPTIONS_SCRIPT))
        question = podcast_manifest.quiz_metadata(quiz)[1]
        self.assertEqual(question["question"], "Which GitHub service?")
        self.assertEqual(question["option_letters"], [
            {"letter": "A", "text": "Option A. GitHub Actions."},
            {"letter": "B", "text": "Option B. Skilljar."},
        ])
        self.assertEqual(question["correct_option"], "A")
        self.assertEqual(question["explanation"], "Use GitHub Actions.")
        self.assertTrue(str(quiz[1]["tts_text"]).endswith("R\u00e9ponds maintenant."))
        self.assertNotIn("OPCION", str(quiz[1]["tts_text"]))
        self.assertNotIn("guitjab", json.dumps(question))

    def test_option_end_marker_is_optional_without_a_trailing_prompt(self):
        script = TAGGED_OPTIONS_SCRIPT.replace("[FIN_OPCIONES]\nR\u00e9ponds maintenant.", "")
        _, quiz = self.app["split_podcast_blocks"](self.app["parse_podcast_blocks"](script))
        question = podcast_manifest.quiz_metadata(quiz)[1]
        self.assertEqual(question["option_letters"][-1], {"letter": "B", "text": "Option B. Skilljar."})
        self.assertTrue(str(quiz[1]["tts_text"]).endswith("Option B. esquil yar."))

    def test_invalid_explicit_option_layouts_are_rejected(self):
        for content in (
            "Question? [OPCION: A] One. [OPCION: A] Duplicate.",
            "Question? [OPCION: A] [OPCION: B] Two.",
            "Question? [OPCION: A] One. [FIN_OPCIONES]",
            "Question? [FIN_OPCIONES] [OPCION: A] One. [OPCION: B] Two.",
            "Question? [OPCION: A] One. [OPCION: B] Two. [FIN_OPCIONES] [FIN_OPCIONES]",
            "Question? [OPCION: A] One. [OPCION: B] Two. [FIN_OPCIONES] [OPCION: C] Three.",
            "Question? [OPCION: AB] One. [OPCION: B] Two.",
            "Question? [OPCION A] One. [OPCION: B] Two.",
            "Question? [OPCION: A] One. [OPCION: B] Two. [FIN_OPCIONES",
        ):
            script = f"[FINAL] End [PREGUNTAS] Intro [PREGUNTA: 1 BLOQUE: 1 OPCION_CORRECTA: A] {content}"
            with self.subTest(content=content), self.assertRaises(ValueError):
                self.app["parse_podcast_blocks"](script)
        with self.assertRaisesRegex(ValueError, "solo se permiten"):
            self.app["parse_podcast_blocks"]("[SECCION] Question? [OPCION: A] One. [OPCION: B] Two.")

    def test_mixer_repeats_final_transition_jingle_after_speech(self):
        blocks = self.app["parse_podcast_blocks"]("[SECCION] Theory [FINAL] Goodbye")
        voice = MagicMock()
        voice.shape = (2, 10)
        jingle = MagicMock()
        jingle.shape = (2, 6)
        jingle.__getitem__.return_value.__add__.return_value.abs.return_value.max.return_value = 0.5
        music_dir = self.root / "music"
        self.app.update({
            "PODCAST_MUSIC_DIR": music_dir,
            "as_stereo": lambda audio: audio,
            "load_audio": Mock(side_effect=lambda path, sr: jingle if path.name == "jingle2.wav" else voice),
            "mix_voice_with_ducked_music": Mock(side_effect=lambda audio, music, sr: audio),
            "torch": SimpleNamespace(cat=Mock()),
            "ta": SimpleNamespace(save=Mock(side_effect=lambda path, audio, sr: Path(path).touch())),
        })
        ranges = self.app["mix_podcast_blocks"](
            blocks, [self.root / "section.wav", self.root / "final.wav"],
            self.root / "combined.wav", 2,
        )
        self.assertEqual(ranges, [(0, 10), (12, 28)])
        parts = self.app["torch"].cat.call_args.args[0]
        self.assertIs(parts[-1], jingle)
        jingle_loads = [
            call for call in self.app["load_audio"].call_args_list
            if call.args[0] == music_dir / "jingle2.wav"
        ]
        self.assertEqual(len(jingle_loads), 2)
        final_only = self.app["parse_podcast_blocks"]("[FINAL] Goodbye")
        self.assertIn("jingle2.wav", self.app["required_podcast_assets"](final_only))
        self.app["torch"].zeros = Mock(return_value=MagicMock())
        ranges_with_gap = self.app["mix_podcast_blocks"](
            blocks, [self.root / "section.wav", self.root / "final.wav"],
            self.root / "with-gap.wav", 2, gap_sec=0.5,
        )
        self.app["torch"].zeros.assert_called_once_with(2, 1)
        self.assertEqual(ranges_with_gap, [(0, 10), (13, 29)])

    def test_quiz_silence_is_exact_and_question_ranges_exclude_it(self):
        class Audio:
            def __init__(self, values):
                self.values = values
                self.shape = (2, len(values))

            def __getitem__(self, key):
                return Audio(self.values[key[-1]])

            def __setitem__(self, key, value):
                self.values[key[-1]] = value.values

        blocks = self.app["parse_podcast_blocks"](
            "[FINAL] Bye [PREGUNTAS] Intro "
            "[PREGUNTA: 1 BLOQUE: 1 OPCION_CORRECTA: A] Q1 "
            "[OPCION: A] One. [OPCION: B] Two. [FIN_OPCIONES] Think now. "
            "[RESPUESTA_1] A1 "
            "[PREGUNTA: 2 BLOQUE: 1 OPCION_CORRECTA: B] Q2 "
            "[OPCION: A] One. [OPCION: B] Two. [RESPUESTA_2] A2 [FIN_PREGUNTAS] End"
        )
        audio_by_name = {
            f"{index}.wav": Audio([index + 1] * 2) for index in range(len(blocks))
        }
        audio_by_name["jingle2.wav"] = Audio([9] * 3)
        audio_by_name["background_music_quiz.wav"] = Audio([8])
        saved = {}
        self.app.update({
            "PODCAST_MUSIC_DIR": self.root,
            "as_stereo": lambda audio: audio,
            "load_audio": lambda path, sr: audio_by_name[path.name],
            "podcast_background_filename": lambda block: None,
            "podcast_transition_filename": lambda current, next_block: None,
            "mix_voice_with_ducked_music": lambda voice, music, sr: voice,
            "torch": SimpleNamespace(
                zeros=lambda channels, count: Audio([0] * count),
                cat=lambda parts, dim: Audio([sample for part in parts for sample in part.values]),
            ),
            "ta": SimpleNamespace(save=lambda path, audio, sr: (saved.update(audio=audio), Path(path).touch())),
        })
        ranges = self.app["mix_podcast_blocks"](
            blocks, [self.root / f"{index}.wav" for index in range(len(blocks))],
            self.root / "combined.wav", 4, gap_sec=0.5,
        )
        samples = saved["audio"].values
        self.assertEqual(ranges[0], (0, 5))
        self.assertEqual(samples[:5], [1, 1, 9, 9, 9])
        for question_index in (2, 4):
            start, end = ranges[question_index]
            answer_start, _ = ranges[question_index + 1]
            self.assertEqual(samples[start:end], [question_index + 1] * 2)
            self.assertEqual(answer_start - end, 20)
            self.assertEqual(samples[end:answer_start], [0] * 20)

    def test_quiz_music_is_continuous_across_questions_and_waits(self):
        try:
            import torch
        except ImportError:
            self.skipTest("PyTorch is required for the audio mixer test")
        blocks = self.app["parse_podcast_blocks"](
            "[FINAL] Bye [PREGUNTAS] Intro "
            "[PREGUNTA: 1 BLOQUE: 1 OPCION_CORRECTA: A] Q1 "
            "[OPCION: A] One. [OPCION: B] Two. [RESPUESTA_1] A1 "
            "[PREGUNTA: 2 BLOQUE: 1 OPCION_CORRECTA: B] Q2 "
            "[OPCION: A] One. [OPCION: B] Two. [RESPUESTA_2] A2 [FIN_PREGUNTAS] End"
        )
        music = torch.tensor([[0.01, 0.02, 0.03, 0.04, 0.05, 0.06, 0.07]])
        audio_by_name = {
            f"{index}.wav": torch.full((1, 4), 0.1) for index in range(len(blocks))
        }
        audio_by_name["jingle2.wav"] = torch.full((1, 3), 0.2)
        audio_by_name["background_music_quiz.wav"] = music
        saved = {}
        mix = self.app["mix_voice_with_ducked_music"]
        self.app.update({
            "PODCAST_MUSIC_DIR": self.root,
            "torch": torch,
            "load_audio": lambda path, sr: audio_by_name[path.name],
            "podcast_background_filename": lambda block: None,
            "mix_voice_with_ducked_music": Mock(side_effect=mix),
            "ta": SimpleNamespace(save=lambda path, audio, sr: (saved.update(audio=audio), Path(path).touch())),
        })
        ranges = self.app["mix_podcast_blocks"](
            blocks, [self.root / f"{index}.wav" for index in range(len(blocks))],
            self.root / "combined.wav", 10,
        )
        self.assertEqual(ranges[0], (0, 7))
        self.assertTrue(torch.equal(saved["audio"][0, :7], torch.tensor([0.1] * 4 + [0.2] * 3)))
        self.assertEqual(self.app["mix_voice_with_ducked_music"].call_count, 1)
        self.assertIs(self.app["mix_voice_with_ducked_music"].call_args.args[1], music)
        quiz_start = ranges[1][0]
        for question_index in (2, 4):
            _, end = ranges[question_index]
            answer_start, _ = ranges[question_index + 1]
            self.assertEqual(answer_start - end, 50)
            for offset in range(25, 30):
                position = end + offset
                expected = music[0, (position - quiz_start) % music.shape[-1]] * 0.32
                self.assertAlmostEqual(saved["audio"][0, position].item(), expected.item(), delta=0.001)

    def test_quiz_music_is_required_only_for_quiz(self):
        required = self.app["required_podcast_assets"]
        blocks = self.app["parse_podcast_blocks"](SCRIPT)
        assets = required(blocks)
        self.assertIn("background_music_quiz.wav", assets)
        self.assertIn("jingle2.wav", assets)
        theory, _ = self.app["split_podcast_blocks"](blocks)
        self.assertNotIn("background_music_quiz.wav", required(theory))

    def configure_synthesis(self):
        self.app.update({
            "CACHE_DIR": self.root,
            "LANGUAGE_MODELS": {"es": {"key": "es-es"}},
            "get_or_load_model": Mock(return_value=SimpleNamespace(sr=24000, generate=Mock(return_value=MagicMock()))),
            "split_text_into_chunks": lambda text: [text],
            "required_podcast_assets": Mock(return_value=set()),
            "persist_reference_audio": lambda path: path,
            "default_audio_for_ui": lambda language: None,
            "concatenate_audio_files": Mock(side_effect=lambda paths, output, sr: output.touch()),
            "ta": SimpleNamespace(save=Mock(side_effect=lambda path, audio, sr: Path(path).touch())),
        })

        def mix(blocks, paths, output, sr, gap_sec=0.0):
            output.touch()
            return [(index, index + 1) for index in range(len(blocks))]

        self.app["mix_podcast_blocks"] = Mock(side_effect=mix)

    def test_synthesis_requires_and_hashes_quiz_music(self):
        required = self.app["required_podcast_assets"]
        self.configure_synthesis()
        self.app["required_podcast_assets"] = required
        self.app["PODCAST_MUSIC_DIR"] = self.root
        for name in required(self.app["parse_podcast_blocks"](SCRIPT)) - {"background_music_quiz.wav"}:
            (self.root / name).write_bytes(b"music")
        synthesize = self.app["synthesize_script"]
        with self.assertRaisesRegex(ValueError, "background_music_quiz.wav"):
            synthesize(SCRIPT, "es", remember_request=False)
        self.app["get_or_load_model"].return_value.generate.assert_not_called()
        music = self.root / "background_music_quiz.wav"
        music.write_bytes(b"first")
        first = synthesize(SCRIPT, "es", remember_request=False)
        first_manifest = self.app["load_json"](first.parent / "manifest.json")
        self.assertEqual(first_manifest["music_assets"][music.name], hashlib.sha256(b"first").hexdigest())
        music.write_bytes(b"second")
        second = synthesize(SCRIPT, "es", remember_request=False)
        self.assertNotEqual(first, second)
        second_manifest = self.app["load_json"](second.parent / "manifest.json")
        self.assertEqual(second_manifest["music_assets"][music.name], hashlib.sha256(b"second").hexdigest())

    def test_synthesis_mixes_quiz_without_speaking_correct_options(self):
        self.configure_synthesis()
        synthesize = self.app["synthesize_script"]
        combined = synthesize(TITLED_SCRIPT, "es", remember_request=False)
        mixed_blocks, mixed_paths, *_ = self.app["mix_podcast_blocks"].call_args.args
        self.assertEqual(len(mixed_paths), 12)
        self.assertEqual([block["tag"] for block in mixed_blocks][-7:], [
            "PREGUNTAS", "PREGUNTA_1", "RESPUESTA_1", "PREGUNTA_12",
            "RESPUESTA_12", "CONTINUAR", "FIN_PREGUNTAS",
        ])
        manifest = self.app["load_json"](combined.parent / "manifest.json")
        self.assertEqual(len(manifest["segments_sec"]), 5)
        self.assertEqual(manifest["quiz_segments_sec"]["PREGUNTA_1"], [6 / 24000, 7 / 24000])
        self.assertEqual(self.app["get_or_load_model"].return_value.generate.call_count, 12)
        self.assertEqual(self.app["get_or_load_model"].return_value.generate.call_args_list[3].args[0], "Theory")
        self.assertFalse(any(
            "TITULO_SECCION" in call.args[0] or SECTION_TITLE in call.args[0]
            for call in self.app["get_or_load_model"].return_value.generate.call_args_list
        ))
        self.assertFalse(any(call.args[0] in ("A", "C") for call in self.app["get_or_load_model"].return_value.generate.call_args_list))
        synthesize(TITLED_SCRIPT, "es", remember_request=False)
        self.assertEqual(self.app["mix_podcast_blocks"].call_count, 1)

    def test_synthesis_sends_only_pronunciations_not_headers_to_tts(self):
        self.configure_synthesis()
        self.app["synthesize_script"](PHONETIC_SCRIPT, "es", remember_request=False)
        calls = self.app["get_or_load_model"].return_value.generate.call_args_list
        texts = [call.args[0] for call in calls]
        self.assertEqual(len(texts), 13)
        self.assertEqual(texts[0], "guitjab")
        self.assertEqual(texts[1], "ei pi ai")
        self.assertEqual(texts[4], "Using guitjab\nTheory with esquil yar.")
        self.assertEqual(texts[7], "Which guitjab service?\nA. guitjab Actions.\nB. esquil yar.")
        self.assertEqual(texts[8], "Use guitjab Actions.")
        spoken = "\n".join(texts)
        for excluded in ("[[", "]]", "|", "GitHub", "Skilljar", "API", "OPCION_CORRECTA", "BLOQUE:"):
            self.assertNotIn(excluded, spoken)
        mixed = self.app["mix_podcast_blocks"].call_args.args[0]
        self.assertEqual([block["tag"] for block in mixed][7:9], ["PREGUNTA_1", "RESPUESTA_1"])

    def test_synthesis_speaks_chapter_number_and_title_without_tags(self):
        self.configure_synthesis()
        script = SCRIPT.replace(
            "[NOMBRE_CAPITULO] Chapter",
            "[NUMERO_CAPITULO] Chapitre 2.\n[NOMBRE_CAPITULO] [[API|ei pi ai]]",
        )
        self.app["synthesize_script"](script, "es", remember_request=False)
        texts = [call.args[0] for call in self.app["get_or_load_model"].return_value.generate.call_args_list]
        self.assertEqual(texts[:3], ["Podcast", "Chapitre 2.", "ei pi ai"])
        self.assertNotIn("[NUMERO_CAPITULO]", "\n".join(texts))

    def test_plain_text_input_uses_phonetic_pronunciation(self):
        self.configure_synthesis()
        self.app["synthesize_script"]("Use [[GitHub|guitjab]].", "es", remember_request=False)
        self.assertEqual(self.app["get_or_load_model"].return_value.generate.call_args.args[0], "Use guitjab.")

    def test_tagged_options_are_spoken_without_tags_and_keep_the_closing_prompt(self):
        self.configure_synthesis()
        self.app["synthesize_script"](TAGGED_OPTIONS_SCRIPT, "es", remember_request=False)
        texts = [call.args[0] for call in self.app["get_or_load_model"].return_value.generate.call_args_list]
        self.assertEqual(len(texts), 13)
        self.assertIn("Option A. guitjab Actions.", texts[7])
        self.assertIn("Option B. esquil yar.", texts[7])
        self.assertTrue(texts[7].endswith("R\u00e9ponds maintenant."))
        self.assertTrue(texts[9].endswith("Tu peux r\u00e9pondre."))
        self.assertEqual(texts[8], "Use guitjab Actions.")
        for excluded in ("[OPCION", "FIN_OPCIONES", "[[", "GitHub", "Skilljar"):
            self.assertNotIn(excluded, "\n".join(texts))

    def test_uppercase_display_normalization_does_not_change_tts_input(self):
        self.configure_synthesis()
        script = TAGGED_OPTIONS_SCRIPT.replace("First section", "FIRST SECTION. MORE TEXT.").replace(
            "Which [[GitHub|guitjab]] service?", "WHICH SERVICE? ANOTHER SENTENCE.",
        )
        self.app["synthesize_script"](script, "es", remember_request=False)
        texts = [call.args[0] for call in self.app["get_or_load_model"].return_value.generate.call_args_list]
        self.assertEqual(texts[3], "FIRST SECTION. MORE TEXT.")
        self.assertTrue(texts[7].startswith("WHICH SERVICE? ANOTHER SENTENCE."))

    def configure_publisher(self):
        scripts_dir = self.root / "scripts"
        scripts_dir.mkdir()
        script = scripts_dir / "demo__es__c01__chapter.txt"
        script.write_text(SCRIPT, encoding="utf-8")
        reference = self.root / "voice.wav"
        reference.write_bytes(b"test reference")
        self.app.update({
            "PUBLISH_DIR": self.root / "publish",
            "LANGUAGE_MODELS": {"es": {"key": "es-es"}},
            "t3_model_filename": lambda language: "model.safetensors",
            "persist_reference_audio": lambda path: path,
            "default_audio_for_ui": lambda language: str(reference),
            "required_podcast_assets": Mock(return_value=set()),
        })
        metadata_reader = patch.object(podcast_manifest, "mp3_metadata", side_effect=lambda path: {
            "duration_sec": 100.24, "bitrate_kbps": 192.0,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        })
        self.app["mp3_metadata"] = metadata_reader.start()
        self.addCleanup(metadata_reader.stop)

        def synthesize(text, *args, **kwargs):
            job_dir = self.root / "job"
            job_dir.mkdir(exist_ok=True)
            combined = job_dir / "combined.wav"
            combined.write_bytes(b"chapter")
            theory, quiz = self.app["split_podcast_blocks"](self.app["parse_podcast_blocks"](text))
            self.app["save_json"](job_dir / "manifest.json", {
                "segments_sec": [[index * 10, (index + 1) * 10] for index in range(len(theory))],
                "quiz_segments_sec": {
                    "PREGUNTA_1": [len(theory) * 10 + 5, len(theory) * 10 + 10],
                    "PREGUNTA_12": [len(theory) * 10 + 20, len(theory) * 10 + 25],
                },
            })
            return combined

        self.app["synthesize_script"] = Mock(side_effect=synthesize)
        self.app["convert_wav_to_mp3"] = Mock(side_effect=lambda wav, mp3: mp3.write_bytes(wav.read_bytes()))
        return scripts_dir, script

    def test_publishing_outputs_metadata_and_protects_existing_versions(self):
        scripts_dir, script = self.configure_publisher()
        publish = self.app["generate_tts_audio"]
        _, result = publish("", str(scripts_dir), None, "es")
        chapter_dir = self.app["PUBLISH_DIR"] / "demo" / "es" / "ch01" / "v1"
        metadata = self.app["load_json"](chapter_dir / "ch01.json")
        self.assertEqual(len(result.splitlines()), 1)
        self.assertEqual(len(metadata["quiz"]), 9)
        self.assertEqual(metadata["schema_version"], 1)
        self.assertEqual([block["order"] for block in metadata["blocks"]], [1, 2, 3])
        self.assertEqual(metadata["blocks"][0]["title"], "Intro")
        self.assertEqual(
            (metadata["blocks"][0]["start_sec"], metadata["blocks"][0]["end_sec"]), (0, 30),
        )
        self.assertEqual(metadata["blocks"][1]["title"], "Theory")
        self.assertEqual(metadata["audio"]["duration_sec"], 100.24)
        self.assertEqual(len(metadata["generated"]["scripts_hash"]), 64)
        self.assertEqual(metadata["generated"]["voice"], podcast_manifest.reference_voice_id(str(self.root / "voice.wav")))
        self.assertEqual(metadata["quiz"][1]["option_letters"], ["A", "B"])
        self.assertEqual(metadata["quiz"][2]["correct_option"], "A")
        self.assertEqual((metadata["quiz"][1]["start_sec"], metadata["quiz"][1]["end_sec"]), (55, 60))
        self.assertEqual((metadata["quiz"][4]["start_sec"], metadata["quiz"][4]["end_sec"]), (70, 75))
        self.assertFalse((chapter_dir / "quiz").exists())
        processed = scripts_dir / "processed" / "demo" / "es" / "ch01" / "v1" / script.name
        self.assertTrue(processed.is_file())
        self.assertFalse((self.root / "job").exists())

        processed.replace(script)
        publish("", str(scripts_dir), None, "es")
        self.assertEqual(self.app["synthesize_script"].call_count, 1)

        processed.replace(script)
        (chapter_dir / "ch01.mp3").unlink()
        with self.assertRaisesRegex(ValueError, "Selecciona una version nueva"):
            publish("", str(scripts_dir), None, "es")
        self.assertEqual(self.app["synthesize_script"].call_count, 1)
        publish("", str(scripts_dir), None, "es", version_input=2)
        self.assertEqual(self.app["synthesize_script"].call_count, 2)
        self.assertTrue((chapter_dir.parent / "v2" / "ch01.mp3").is_file())
        self.assertFalse((chapter_dir / "ch01.mp3").exists())

    def test_publisher_requires_quiz_music_and_detects_changes(self):
        required = self.app["required_podcast_assets"]
        scripts_dir, script = self.configure_publisher()
        self.app["required_podcast_assets"] = required
        self.app["PODCAST_MUSIC_DIR"] = self.root
        for name in required(self.app["parse_podcast_blocks"](SCRIPT)) - {"background_music_quiz.wav"}:
            (self.root / name).write_bytes(b"music")
        publish = self.app["generate_tts_audio"]
        with self.assertRaisesRegex(ValueError, "background_music_quiz.wav"):
            publish("", str(scripts_dir), None, "es")
        self.app["synthesize_script"].assert_not_called()
        music = self.root / "background_music_quiz.wav"
        music.write_bytes(b"first")
        publish("", str(scripts_dir), None, "es")
        processed = scripts_dir / "processed" / "demo" / "es" / "ch01" / "v1" / script.name
        processed.replace(script)
        music.write_bytes(b"second")
        with self.assertRaisesRegex(ValueError, "otra configuracion"):
            publish("", str(scripts_dir), None, "es")
        self.assertEqual(self.app["synthesize_script"].call_count, 1)

    def test_publisher_uses_exact_section_title_without_changing_timings(self):
        scripts_dir, script = self.configure_publisher()
        script.write_text(TITLED_SCRIPT, encoding="utf-8")
        self.app["generate_tts_audio"]("", str(scripts_dir), None, "es")
        manifest = self.app["load_json"](
            self.app["PUBLISH_DIR"] / "demo" / "es" / "ch01" / "v1" / "ch01.json",
        )
        self.assertEqual(len(manifest["blocks"]), 3)
        section = manifest["blocks"][1]
        self.assertEqual(section["title"], SECTION_TITLE)
        self.assertEqual((section["start_sec"], section["end_sec"]), (30, 40))

    def test_publisher_uses_only_chapter_name_and_groups_number_into_intro(self):
        scripts_dir, script = self.configure_publisher()
        script.write_text(SCRIPT.replace(
            "[NOMBRE_CAPITULO] Chapter",
            "[NUMERO_CAPITULO] Chapitre 2.\n[NOMBRE_CAPITULO] Architecture agentique",
        ), encoding="utf-8")
        self.app["generate_tts_audio"]("", str(scripts_dir), None, "es")
        manifest = self.app["load_json"](
            self.app["PUBLISH_DIR"] / "demo" / "es" / "ch01" / "v1" / "ch01.json",
        )
        self.assertEqual(manifest["title"], "Architecture agentique")
        self.assertEqual([block["title"] for block in manifest["blocks"]], ["Intro", "Theory", "Goodbye"])
        self.assertEqual(
            (manifest["blocks"][0]["start_sec"], manifest["blocks"][0]["end_sec"]), (0, 40),
        )
        self.assertEqual(manifest["blocks"][1]["start_sec"], 40)

    def test_new_question_manifest_uses_original_text_and_actual_block_orders(self):
        scripts_dir, script = self.configure_publisher()
        script.unlink()
        intro, rest = PHONETIC_SCRIPT.split("[SECCION]", 1)
        sections, quiz = ("[SECCION]" + rest).split("[PREGUNTAS]", 1)
        for index, content in enumerate((intro, sections, "[PREGUNTAS]" + quiz), start=1):
            (scripts_dir / f"demo__es__c01-b{index:02d}__block.txt").write_text(content, encoding="utf-8")
        self.app["generate_tts_audio"]("", str(scripts_dir), None, "es")
        manifest = self.app["load_json"](
            self.app["PUBLISH_DIR"] / "demo" / "es" / "ch01" / "v1" / "ch01.json",
        )
        self.assertEqual(manifest["title"], "Api")
        self.assertEqual(manifest["blocks"][2]["title"], "Using GitHub")
        questions = [entry for entry in manifest["quiz"] if entry["tag"].startswith("PREGUNTA_")]
        self.assertEqual([question["block_order"] for question in questions], [3, 2])
        self.assertEqual([question["question_number"] for question in questions], [1, 12])
        self.assertEqual(questions[0]["question"], "Which GitHub service?")
        self.assertEqual(questions[0]["explanation"], "Use GitHub Actions.")
        self.assertEqual(questions[0]["option_letters"][0], {"letter": "A", "text": "GitHub Actions."})
        self.assertEqual(questions[0]["correct_option"], "A")
        self.assertEqual((questions[0]["start_sec"], questions[0]["end_sec"]), (65, 70))
        serialized = json.dumps(manifest)
        for excluded in ("[[", "]]", "guitjab", "esquil yar", "ei pi ai", "OPCION_CORRECTA_"):
            self.assertNotIn(excluded, serialized)
        podcast_manifest.validate_chapter_manifest(manifest)
        for changes in (
            {"block_order": 99}, {"question_number": 2}, {"question": ""},
            {"explanation": ""}, {"correct_option": "Z"},
            {"option_letters": [{"letter": "A", "text": ""}]},
        ):
            previous = questions[0].copy()
            questions[0].update(changes)
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                podcast_manifest.validate_chapter_manifest(manifest)
            questions[0].clear()
            questions[0].update(previous)

    def test_question_cannot_reference_nonexistent_section(self):
        scripts_dir, script = self.configure_publisher()
        script.write_text(PHONETIC_SCRIPT.replace("BLOQUE: 2", "BLOQUE: 3"), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "BLOQUE que no existe"):
            self.app["generate_tts_audio"]("", str(scripts_dir), None, "es")
        self.app["synthesize_script"].assert_not_called()

    def test_published_manifest_does_not_include_option_tags_or_closing_prompts(self):
        scripts_dir, script = self.configure_publisher()
        script.write_text(TAGGED_OPTIONS_SCRIPT, encoding="utf-8")
        self.app["generate_tts_audio"]("", str(scripts_dir), None, "es")
        manifest = self.app["load_json"](
            self.app["PUBLISH_DIR"] / "demo" / "es" / "ch01" / "v1" / "ch01.json",
        )
        question = manifest["quiz"][1]
        self.assertEqual(question["block_order"], 3)
        self.assertEqual(question["question"], "Which GitHub service?")
        self.assertEqual(question["option_letters"][-1], {"letter": "B", "text": "Option B. Skilljar."})
        self.assertEqual((question["start_sec"], question["end_sec"]), (65, 70))
        serialized = json.dumps(manifest, ensure_ascii=False)
        for excluded in ("[OPCION", "FIN_OPCIONES", "R\u00e9ponds maintenant.", "Tu peux r\u00e9pondre.", "guitjab"):
            self.assertNotIn(excluded, serialized)
        podcast_manifest.validate_chapter_manifest(manifest)

    def test_published_manifest_uses_one_initial_capital_for_all_caps_text(self):
        scripts_dir, script = self.configure_publisher()
        content = TAGGED_OPTIONS_SCRIPT.replace(
            "[NOMBRE_CAPITULO] [[API|ei pi ai]]", "[NOMBRE_CAPITULO] CHAPTER 2. INTRODUCTION.",
        ).replace(
            "Using [[GitHub|guitjab]]", "SECOND SECTION. MORE TEXT.",
        ).replace(
            "Which [[GitHub|guitjab]] service?", "\u00bfQU\u00c9 SERVICIO?\nOTRA FRASE.",
        )
        script.write_text(content, encoding="utf-8")
        self.app["generate_tts_audio"]("", str(scripts_dir), None, "es")
        manifest = self.app["load_json"](
            self.app["PUBLISH_DIR"] / "demo" / "es" / "ch01" / "v1" / "ch01.json",
        )
        self.assertEqual(manifest["title"], "Chapter 2. introduction")
        self.assertEqual(manifest["blocks"][2]["title"], "Second section. more text")
        self.assertEqual(manifest["quiz"][1]["question"], "\u00bfQu\u00e9 servicio?\notra frase.")
        self.assertIn("CHAPTER 2. INTRODUCTION.", self.app["synthesize_script"].call_args.args[0])

    def test_export_failure_keeps_scripts_and_cached_audio_for_retry(self):
        scripts_dir, script = self.configure_publisher()
        def fail_on_quiz(wav, mp3):
            raise OSError("Encoder failed")

        self.app["convert_wav_to_mp3"].side_effect = fail_on_quiz
        with self.assertRaisesRegex(OSError, "Encoder failed"):
            self.app["generate_tts_audio"]("", str(scripts_dir), None, "es")
        self.assertTrue(script.is_file())
        self.assertTrue((self.root / "job" / "combined.wav").is_file())
        self.assertFalse(list(self.app["PUBLISH_DIR"].rglob("*.json")))

    def test_multifile_chapter_keeps_quiz_out_of_theory_metadata(self):
        scripts_dir, script = self.configure_publisher()
        intro, body = SCRIPT.split("[SECCION]", 1)
        theory, quiz = ("[SECCION]" + body).split("[PREGUNTAS]", 1)
        script.unlink()
        for index, content in enumerate((intro, theory, "[PREGUNTAS]" + quiz), start=1):
            path = scripts_dir / f"demo__es__c01-b{index:02d}__block.txt"
            path.write_text(content, encoding="utf-8")
        self.app["generate_tts_audio"]("", str(scripts_dir), None, "es")
        metadata = self.app["load_json"](self.app["PUBLISH_DIR"] / "demo" / "es" / "ch01" / "v1" / "ch01.json")
        self.assertEqual(len(metadata["blocks"]), 3)
        self.assertEqual(metadata["blocks"][0]["end_sec"], 30)
        self.assertEqual(metadata["blocks"][-1]["start_sec"], 40)
        self.assertEqual(metadata["blocks"][-1]["end_sec"], 50)
        self.assertEqual(len(metadata["quiz"]), 9)

    def test_text_mode_returns_combined_wav_and_single_mp3(self):
        self.configure_publisher()
        combined, result = self.app["generate_tts_audio"](SCRIPT, "", None, "es")
        self.assertEqual(Path(combined).read_bytes(), b"chapter")
        self.assertEqual(Path(result).read_bytes(), b"chapter")
        self.assertEqual(Path(result).name, "combined.mp3")
        self.assertTrue((Path(combined).parent / "manifest.json").is_file())

    def test_changed_voice_or_settings_cannot_overwrite_same_version(self):
        scripts_dir, script = self.configure_publisher()
        publish = self.app["generate_tts_audio"]
        publish("", str(scripts_dir), None, "es")
        processed = scripts_dir / "processed" / "demo" / "es" / "ch01" / "v1" / script.name
        processed.replace(script)
        for kwargs in ({"speed_input": 1.1}, {"gap_sec_input": 0.5}):
            with self.subTest(kwargs=kwargs), self.assertRaisesRegex(ValueError, "otra configuracion"):
                publish("", str(scripts_dir), None, "es", **kwargs)
        self.app["t3_model_filename"] = lambda language: "different-model.safetensors"
        with self.assertRaisesRegex(ValueError, "otra configuracion"):
            publish("", str(scripts_dir), None, "es")
        self.app["t3_model_filename"] = lambda language: "model.safetensors"
        self.app["PODCAST_MIX_VERSION"] += 1
        with self.assertRaisesRegex(ValueError, "otra configuracion"):
            publish("", str(scripts_dir), None, "es")
        self.app["PODCAST_MIX_VERSION"] -= 1
        (self.root / "voice.wav").write_bytes(b"different voice")
        with self.assertRaisesRegex(ValueError, "otra configuracion"):
            publish("", str(scripts_dir), None, "es")
        self.assertTrue(script.is_file())
        self.assertEqual(self.app["synthesize_script"].call_count, 1)

    def test_publication_requires_real_reference_and_chapter_title(self):
        scripts_dir, script = self.configure_publisher()
        self.app["default_audio_for_ui"] = lambda language: None
        with self.assertRaisesRegex(ValueError, "Falta la voz"):
            self.app["generate_tts_audio"]("", str(scripts_dir), None, "es")
        script.write_text(SCRIPT.replace("[NOMBRE_CAPITULO] Chapter\n", ""), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "falta el titulo"):
            self.app["generate_tts_audio"]("", str(scripts_dir), None, "es")
        self.app["synthesize_script"].assert_not_called()


if __name__ == "__main__":
    unittest.main()
