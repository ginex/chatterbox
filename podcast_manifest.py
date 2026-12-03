"""Chapter publication metadata, independent of the TTS runtime and Gradio."""

import hashlib
import json
import math
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence


def positive_version(value: int | float) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("La version debe ser un entero positivo.")
    if not math.isfinite(value) or value < 1 or int(value) != value:
        raise ValueError("La version debe ser un entero positivo.")
    return int(value)


def validate_gap(value: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("gap_sec debe ser un numero finito mayor o igual que cero.")
    if not math.isfinite(value) or value < 0:
        raise ValueError("gap_sec debe ser un numero finito mayor o igual que cero.")
    return float(value)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def scripts_hash(paths: Sequence[Path]) -> str:
    digest = hashlib.sha256(b"chatterbox-scripts-v1\0")
    for path in sorted(paths, key=lambda source: source.name):
        name = path.name.encode("utf-8")
        content = path.read_bytes()
        for value in (name, content):
            digest.update(len(value).to_bytes(8, "big"))
            digest.update(value)
    return digest.hexdigest()


def reference_voice_id(path: str | None) -> str:
    if not path or not Path(path).is_file() or Path(path).stat().st_size == 0:
        raise ValueError(
            "Falta la voz: selecciona o sube un audio de referencia local no vacio en Gradio."
        )
    return f"reference-sha256:{sha256_file(Path(path))}"


def request_hash(configuration: dict) -> str:
    payload = json.dumps(
        configuration, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def chapter_prefix(podcast: str, language: str, chapter: int, version: int) -> str:
    if not podcast or podcast in (".", "..") or re.search(r"[/\\:]", podcast):
        raise ValueError("El identificador de podcast debe ser un unico componente de ruta.")
    if not re.fullmatch(r"[a-z]{2}", language):
        raise ValueError("El idioma debe ser un codigo de dos letras minusculas.")
    chapter = positive_version(chapter)
    version = positive_version(version)
    return f"{podcast}/{language}/ch{chapter:02d}/v{version}"


def render_script_text(text: str, *, phonetic: bool = False) -> str:
    pattern = r"\[\[([^\[\]|\r\n]+)\|([^\[\]|\r\n]+)\]\]"

    def replace(match: re.Match[str]) -> str:
        original, pronunciation = (part.strip() for part in match.groups())
        if not original or not pronunciation:
            raise ValueError("Cada [[original|fonetica]] debe contener ambos textos.")
        return pronunciation if phonetic else original

    rendered = re.sub(pattern, replace, text)
    if "[[" in rendered or "]]" in rendered:
        raise ValueError("Formato de pronunciacion no valido; usa [[original|fonetica]].")
    return rendered


def normalize_manifest_text(text: str) -> str:
    if not text.isupper():
        return text
    lowered = text.lower()
    for index, character in enumerate(lowered):
        if character.isalpha():
            return lowered[:index] + character.upper() + lowered[index + 1:]
    return lowered


def parse_question_options(text: str) -> tuple[str, list[dict[str, str]], str] | None:
    pattern = re.compile(r"\[(OPCION\b[^\]\r\n]*|FIN_OPCIONES\b[^\]\r\n]*)\]", re.IGNORECASE)
    matches = list(pattern.finditer(text))
    speech = pattern.sub("", text).strip()
    if re.search(r"\[(?:OPCION\b|FIN_OPCIONES\b)", speech, re.IGNORECASE):
        raise ValueError("Etiqueta de opcion sin cerrar; usa [OPCION: A] y [FIN_OPCIONES].")
    if not matches:
        return None

    question = text[:matches[0].start()].strip()
    options = []
    for index, match in enumerate(matches):
        marker = match[1].strip().upper()
        if marker == "FIN_OPCIONES":
            if not options or index != len(matches) - 1:
                raise ValueError("[FIN_OPCIONES] debe aparecer una sola vez, despues de la ultima opcion.")
            continue
        option = re.fullmatch(r"OPCION\s*:\s*([A-Z])\s*", marker)
        if option is None:
            raise ValueError("Etiqueta de opcion no valida; usa [OPCION: A].")
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        option_text = text[match.end():end].strip()
        if not option_text:
            raise ValueError(f"[OPCION: {option[1]}] debe contener texto.")
        options.append({"letter": option[1], "text": option_text})

    letters = [option["letter"] for option in options]
    if not question or len(letters) < 2 or len(set(letters)) != len(letters):
        raise ValueError("Cada pregunta requiere texto y al menos dos opciones con letras distintas.")
    return question, options, speech


def quiz_question_numbers(tags: set[str]) -> set[str]:
    shared = {"PREGUNTAS", "FIN_PREGUNTAS"}
    tags = tags - {"CONTINUAR"}  # opcional
    questions = {
        tag.removeprefix("PREGUNTA_")
        for tag in tags if re.fullmatch(r"PREGUNTA_[1-9]\d*", tag)
    }
    if not questions:
        raise ValueError("El quiz debe contener al menos una PREGUNTA_N.")
    expected = shared | {
        f"{prefix}_{number}"
        for number in questions for prefix in ("PREGUNTA", "RESPUESTA")
    }
    optional = {f"OPCION_CORRECTA_{number}" for number in questions}
    if not expected <= tags or tags - expected - optional:
        raise ValueError(
            f"Quiz incompleto o etiquetas sin pregunta: {', '.join(sorted(tags ^ expected))}"
        )
    return questions


def quiz_metadata(blocks: list[dict]) -> list[dict]:
    if not blocks:
        return []
    by_tag = {str(block["tag"]): render_script_text(str(block["text"])).strip() for block in blocks}
    source_blocks = {str(block["tag"]): block for block in blocks}
    if len(by_tag) != len(blocks) or any(not text for text in by_tag.values()):
        raise ValueError("Las etiquetas de quiz deben ser unicas y tener texto.")
    questions = quiz_question_numbers(set(by_tag))
    tags = list(by_tag)
    if tags[0] != "PREGUNTAS" or tags[-1] != "FIN_PREGUNTAS":
        raise ValueError("El quiz debe empezar con PREGUNTAS y terminar con FIN_PREGUNTAS.")
    for number in questions:
        index = tags.index(f"PREGUNTA_{number}")
        following = (
            [f"RESPUESTA_{number}"] if "correct_option" in source_blocks[f"PREGUNTA_{number}"]
            else [f"OPCION_CORRECTA_{number}", f"RESPUESTA_{number}"]
        )
        if tags[index + 1:index + 1 + len(following)] != following:
            raise ValueError(f"PREGUNTA_{number} debe ir seguida de su opcion correcta y respuesta.")
    metadata = {tag: {"tag": tag} for tag in by_tag}
    option_pattern = re.compile(r"(?<!\w)(?:\(([A-Za-z])\)|([A-Za-z])[.):])\s+")
    for number in questions:
        tag = f"PREGUNTA_{number}"
        tagged_options = parse_question_options(by_tag[tag])
        if tagged_options is not None:
            question, options, _ = tagged_options
            letters = [option["letter"] for option in options]
        else:
            matches = list(option_pattern.finditer(by_tag[tag]))
            letters = [(match.group(1) or match.group(2)).upper() for match in matches]
            if len(letters) < 2 or len(set(letters)) != len(letters):
                raise ValueError(f"[{tag}]: identifica al menos dos alternativas distintas con A., B., A) o (A).")
            question = by_tag[tag][:matches[0].start()].strip()
            options = []
            for index, match in enumerate(matches):
                end = matches[index + 1].start() if index + 1 < len(matches) else len(by_tag[tag])
                option_text = by_tag[tag][match.end():end].strip()
                if not option_text:
                    raise ValueError(f"[{tag}]: hay una alternativa sin texto.")
                options.append({"letter": letters[index], "text": option_text})
        correct_tag = f"OPCION_CORRECTA_{number}"
        source = source_blocks[tag]
        correct = str(source.get("correct_option", by_tag.get(correct_tag, ""))).strip().upper()
        if not re.fullmatch(r"[A-Z]", correct) or correct not in letters:
            raise ValueError(f"[{correct_tag}] debe contener solo una letra incluida en [{tag}].")
        if "correct_option" in source:
            if correct_tag in by_tag:
                raise ValueError(f"[{tag}]: la opcion correcta no debe repetirse en otra etiqueta.")
            block_number = source.get("block_number")
            if not question or type(block_number) is not int or block_number < 1:
                raise ValueError(f"[{tag}]: faltan el texto de pregunta o un BLOQUE positivo.")
            metadata[tag].update(
                question_number=int(number), block_order=block_number,
                question=question, explanation=by_tag[f"RESPUESTA_{number}"],
                option_letters=options, correct_option=correct,
            )
        else:
            metadata[tag]["option_letters"] = letters
            metadata[correct_tag]["correct_option"] = correct
    return list(metadata.values())


def mp3_metadata(path: Path) -> dict:
    from mutagen import MutagenError
    from mutagen.mp3 import MP3

    try:
        info = MP3(path).info
    except MutagenError as error:
        raise ValueError(f"MP3 final no valido: {path.name}: {error}") from error
    return {
        "duration_sec": info.length,
        "bitrate_kbps": info.bitrate / 1000,
        "sha256": sha256_file(path),
    }


def require_fields(data: dict, fields: Sequence[str], context: str) -> None:
    if not isinstance(data, dict):
        raise ValueError(f"{context} debe ser un objeto.")
    missing = set(fields) - data.keys()
    if missing:
        raise ValueError(f"Faltan datos obligatorios en {context}: {', '.join(sorted(missing))}.")


def validate_chapter_manifest(manifest: dict) -> None:
    require_fields(
        manifest, ("schema_version", "podcast", "language", "chapter", "title", "audio", "blocks", "quiz", "generated"),
        "manifest",
    )
    if type(manifest["schema_version"]) is not int or manifest["schema_version"] != 1:
        raise ValueError("schema_version debe ser 1.")
    audio = manifest["audio"]
    require_fields(audio, ("r2_key", "duration_sec", "bitrate_kbps", "sha256"), "audio")
    if type(manifest["chapter"]) is not int:
        raise ValueError("chapter debe ser un entero positivo.")
    key = audio["r2_key"]
    version_match = re.search(r"/v([1-9]\d*)/ch\d+\.mp3$", key)
    if not version_match:
        raise ValueError("El audio debe tener una ruta versionada vN.")
    prefix = chapter_prefix(
        manifest["podcast"], manifest["language"], manifest["chapter"], int(version_match[1]),
    )
    if key != f"{prefix}/ch{manifest['chapter']:02d}.mp3":
        raise ValueError("La ruta del MP3 no corresponde al capitulo.")
    if not isinstance(manifest.get("title"), str) or not manifest["title"].strip():
        raise ValueError("Falta el titulo real del capitulo en [NOMBRE_CAPITULO].")
    for field in ("duration_sec", "bitrate_kbps"):
        value = audio[field]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
            raise ValueError(f"audio.{field} debe ser un numero finito positivo.")
    generated = manifest["generated"]
    require_fields(
        generated, ("date", "tts", "model", "voice", "gap_sec", "scripts_hash", "podcast_mix_version"),
        "generated",
    )
    for field in ("tts", "model", "voice"):
        value = generated.get(field)
        if not isinstance(value, str) or not value.strip() or value.lower() in ("default", "unknown"):
            raise ValueError(f"Falta configuracion obligatoria: generated.{field}.")
    validate_gap(generated["gap_sec"])
    positive_version(generated["podcast_mix_version"])
    hashes = [audio["sha256"], generated["scripts_hash"]]
    if "request_hash" in generated:
        hashes.append(generated["request_hash"])
    for value in hashes:
        if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
            raise ValueError("Los hashes deben ser SHA-256 completos en hexadecimal minusculo.")
    date = datetime.fromisoformat(generated["date"].replace("Z", "+00:00"))
    if date.utcoffset() is None or date.utcoffset().total_seconds() != 0:
        raise ValueError("generated.date debe ser una fecha ISO 8601 UTC.")
    blocks = manifest["blocks"]
    if not blocks:
        raise ValueError("El capitulo debe contener bloques de teoria.")
    previous_end = 0
    for order, block in enumerate(blocks, start=1):
        require_fields(block, ("order", "title", "script", "start_sec", "end_sec"), "blocks")
        if type(block["order"]) is not int or block["order"] != order:
            raise ValueError("Los bloques deben estar ordenados consecutivamente desde 1.")
        start, end = block["start_sec"], block["end_sec"]
        if any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) for value in (start, end)):
            raise ValueError("Los tiempos de bloque deben ser numeros finitos.")
        if not 0 <= start < end <= audio["duration_sec"]:
            raise ValueError(f"Tiempos invalidos en el bloque {order}.")
        if start < previous_end:
            raise ValueError(f"Solapamiento o desorden cronologico en el bloque {order}.")
        previous_end = end
        script = block["script"]
        if not isinstance(script, str) or not script or re.search(r"[/\\:]", script) or script in (".", ".."):
            raise ValueError("script debe ser un nombre de archivo fuente, no una ruta local.")
    quiz = manifest["quiz"]
    tags = {entry["tag"] for entry in quiz}
    if len(tags) != len(quiz):
        raise ValueError("Etiquetas de quiz repetidas en el manifest.")
    if quiz:
        quiz_question_numbers(tags)
    by_tag = {entry["tag"]: entry for entry in quiz}
    for entry in quiz:
        tag = entry["tag"]
        if "r2_key" in entry:
            raise ValueError(f"El quiz no debe incluir MP3 separados: {tag}.")
        if re.fullmatch(r"PREGUNTA_[1-9]\d*", tag):
            require_fields(entry, ("start_sec", "end_sec"), tag)
            start, end = entry["start_sec"], entry["end_sec"]
            if any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) for value in (start, end)):
                raise ValueError(f"Los tiempos de {tag} deben ser numeros finitos.")
            if not previous_end <= start < end <= audio["duration_sec"]:
                raise ValueError(f"Tiempos invalidos o desordenados en {tag}.")
            previous_end = end
            options = entry.get("option_letters", [])
            if any(field in entry for field in ("question_number", "question", "explanation", "block_order", "correct_option")):
                require_fields(entry, ("question_number", "question", "explanation", "block_order", "correct_option"), tag)
                if type(entry["question_number"]) is not int or entry["question_number"] != int(tag.removeprefix("PREGUNTA_")):
                    raise ValueError(f"question_number no valido: {tag}.")
                if type(entry["block_order"]) is not int or entry["block_order"] not in {block["order"] for block in blocks}:
                    raise ValueError(f"block_order no valido: {tag}.")
                for field in ("question", "explanation"):
                    if not isinstance(entry[field], str) or not entry[field].strip():
                        raise ValueError(f"{field} no valido: {tag}.")
                if not isinstance(options, list) or any(
                    not isinstance(option, dict) or not isinstance(option.get("letter"), str)
                    or not isinstance(option.get("text"), str) or not option["text"].strip()
                    for option in options
                ):
                    raise ValueError(f"option_letters no valido: {tag}.")
                letters = [option["letter"] for option in options]
                correct = entry["correct_option"]
            else:
                letters = options
                correct = by_tag.get(tag.replace("PREGUNTA_", "OPCION_CORRECTA_"), {}).get("correct_option")
            if (
                not isinstance(letters, list) or len(letters) < 2
                or any(not isinstance(letter, str) or not re.fullmatch("[A-Z]", letter) for letter in letters)
                or len(set(letters)) != len(letters)
            ):
                raise ValueError(f"option_letters no valido: {tag}.")
            if correct not in letters:
                raise ValueError(f"correct_option no coincide con option_letters: {tag}.")


def build_chapter_manifest(
    *, podcast: str, language: str, chapter: int, version: int, title: str,
    mp3_path: Path, blocks: list[dict], quiz: list[dict], generated: dict,
) -> dict:
    prefix = chapter_prefix(podcast, language, chapter, version)
    manifest = {
        "schema_version": 1,
        "podcast": podcast,
        "language": language,
        "chapter": chapter,
        "title": normalize_manifest_text(title),
        "audio": {"r2_key": f"{prefix}/ch{chapter:02d}.mp3", **mp3_metadata(mp3_path)},
        "blocks": [
            {**block, "title": normalize_manifest_text(block["title"])}
            for block in sorted(blocks, key=lambda block: block["order"])
        ],
        "quiz": [
            {**entry, "question": normalize_manifest_text(entry["question"])}
            if "question" in entry else dict(entry)
            for entry in quiz
        ],
        "generated": {**generated, "date": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")},
    }
    validate_chapter_manifest(manifest)
    return manifest
