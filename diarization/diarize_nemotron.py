"""NVIDIA Nemotron-3-Diarization inference: audio file -> speaker turns and voice prints (opt-in alternative to pyannote)."""
import math
from typing import Callable

from diarization.diarize import CONFIDENCE_BIN_SECONDS
from lib import model_offline
from voice.voice_id import cosine_similarity

MODEL_ID = "nvidia/Nemotron-3-Diarization"
MODEL_LABEL = "nemotron-3-diarization"
SAMPLE_RATE = 16000
PYANNOTE_REPO = "pyannote/speaker-diarization-community-1"
# Voice prints must come from the embedding model community-1 uses, or they would not be
# comparable with the prints enrolled voices were saved from.
MIN_PRINT_TURN_SECONDS = 1.0
MAX_PRINT_SPEECH_SECONDS = 600.0
PRINT_PIECE_SECONDS = 30.0


class NemotronUnavailable(RuntimeError):
    """Nemotron can't run on this PC (a package or the model is missing): the
    only case where speaker detection may use pyannote instead."""


# The first transformers release with the nemotron3_diarization model type; older ones
# fail to load it with a KeyError.
MIN_TRANSFORMERS = "5.18"


def missing_packages() -> list[str]:
    """The Diagnostics package keys Nemotron still needs on this PC, in install order;
    transformers is listed when it is missing or older than MIN_TRANSFORMERS. Nothing
    is imported."""
    import diagnostics
    missing = [name for name in ("librosa", "torch") if not diagnostics.check_dependency(name)]
    if (not diagnostics.check_dependency("transformers")
            or diagnostics.below_min_version(diagnostics.get_installed_version("transformers"),
                                             MIN_TRANSFORMERS)):
        missing.insert(0, "transformers")
    return missing


def packages_problem():
    """A plain sentence saying what to install before Nemotron can run, or None."""
    missing = missing_packages()
    if not missing:
        return None
    import diagnostics
    # Installing the pack leaves an installed transformers as it is, so an old one needs Update.
    old = "transformers" in missing and diagnostics.check_dependency("transformers")
    fix = ("Update transformers and install the Speaker detection pack" if old
           else "Install the Speaker detection pack")
    return (f"Nemotron speaker detection needs transformers {MIN_TRANSFORMERS} or newer, librosa "
            f"and torch (missing or too old: {', '.join(missing)}). {fix} in Diagnostics > Packages.")


def turns_from_segments(segments, probs=None, frame_seconds: float = 0.01) -> list[dict]:
    """The model's {Start, End, Speaker} dicts as the app's turn dicts. Labels
    match pyannote's SPEAKER_NN so saved turns and merge_speakers need no change.
    With probs (frames x speakers, the model's per-frame speaker probabilities)
    each turn also gets "confidence" (confidence_bins), which merge_speakers uses
    to leave unsure lines blank."""
    turns = []
    for seg in segments:
        start, end = float(seg["Start"]), float(seg["End"])
        if end > start:
            turn = {"start": start, "end": end, "speaker": f"SPEAKER_{int(seg['Speaker']):02d}"}
            if probs is not None:
                turn["confidence"] = confidence_bins(probs, start, end, int(seg["Speaker"]),
                                                     frame_seconds)
            turns.append(turn)
    return sorted(turns, key=lambda t: (t["start"], t["end"]))


def confidence_bins(probs, start: float, end: float, speaker: int, frame_seconds: float) -> list:
    """The turn's own speaker's mean probability per CONFIDENCE_BIN_SECONDS from the
    turn's start (the last bin may be shorter), to two decimals. Binned rather than
    kept per frame, which would make the saved turns file ten times bigger."""
    first, last = round(start / frame_seconds), round(end / frame_seconds)
    per_bin = max(1, round(CONFIDENCE_BIN_SECONDS / frame_seconds))
    own = probs[first:last, speaker]
    return [round(float(own[i:i + per_bin].mean()), 2) for i in range(0, len(own), per_bin)]


def limit_speakers(turns: list, prints: dict, count) -> tuple[list, dict]:
    """(turns, prints) with at most `count` speakers: the model can't be told the count and
    tends to invent extra ones. The `count` speakers with the most talk time keep their
    labels and prints, and each other label joins one of them, so two main speakers who
    sound alike are never merged with each other. It joins the closest voice print; with no
    prints for it and every kept speaker, the one whose turns are nearest in time to its own (a split-off voice
    sits right against the speech it was cut from), then the one who talks most. No count,
    or no more speakers than it, changes nothing: speakers are never split."""
    spoken: dict = {}
    for t in turns:
        spoken[t["speaker"]] = spoken.get(t["speaker"], 0.0) + t["end"] - t["start"]
    if count == 1:
        # The confidence says which of several voices this is; with one speaker there is
        # no such doubt, and the cutoff would only leave their lines blank.
        turns = [{k: v for k, v in t.items() if k != "confidence"} for t in turns]
    if not count or len(spoken) <= count:
        return turns, prints
    ranked = sorted(spoken, key=lambda s: (-spoken[s], s))
    keep, extras = ranked[:count], ranked[count:]
    target = {s: s for s in keep}
    for extra in extras:
        if prints.get(extra) and all(prints.get(k) for k in keep):
            target[extra] = max(keep, key=lambda k: cosine_similarity(prints[extra], prints[k]))
        else:
            target[extra] = _nearest_in_time(turns, extra, keep)
    # "merged" keeps a moved turn's doubt from blanking a line the kept speaker's own turns settle.
    moved = [t if t["speaker"] in keep else {**t, "speaker": target[t["speaker"]], "merged": True}
             for t in turns]
    return _join_overlaps(moved), {k: v for k, v in prints.items() if k in keep}


def _nearest_in_time(turns: list, extra: str, keep: list) -> str:
    """Each of the extra speaker's turns votes, with its length, for the kept speaker
    with the smallest silence to it. `keep` is ordered by talk time, which breaks ties."""
    kept = [t for t in turns if t["speaker"] in keep]
    votes = dict.fromkeys(keep, 0.0)
    for t in (t for t in turns if t["speaker"] == extra):
        nearest = min(kept, key=lambda k: (max(0.0, k["start"] - t["end"], t["start"] - k["end"]),
                                           keep.index(k["speaker"])))
        votes[nearest["speaker"]] += t["end"] - t["start"]
    return max(keep, key=lambda k: votes[k])


def _join_overlaps(turns: list) -> list:
    """Turns of one speaker that overlap become one, or the shared time would be counted
    twice when lines are matched and in each speaker's share."""
    groups: list[list] = []
    open_group: dict = {}
    for t in sorted(turns, key=lambda t: (t["start"], t["end"])):
        group = open_group.get(t["speaker"])
        if group and t["start"] < max(g["end"] for g in group):
            group.append(t)
        else:
            open_group[t["speaker"]] = group = [t]
            groups.append(group)
    return [_join(group) for group in groups]


def _join(group: list) -> dict:
    if len(group) == 1:
        return group[0]
    start, end = group[0]["start"], max(t["end"] for t in group)
    joined = {"start": start, "end": end, "speaker": group[0]["speaker"]}
    if all(t.get("merged") for t in group):
        joined["merged"] = True
    if all(t.get("confidence") for t in group):
        bins = []
        for i in range(math.ceil((end - start) / CONFIDENCE_BIN_SECONDS - 1e-6)):
            at = min(start + (i + 0.5) * CONFIDENCE_BIN_SECONDS, end - 1e-6)
            heard = [t["confidence"][min(int((at - t["start"]) / CONFIDENCE_BIN_SECONDS),
                                         len(t["confidence"]) - 1)]
                     for t in group if t["start"] <= at < t["end"]]
            bins.append(max(heard, default=0.0))
        joined["confidence"] = bins
    return joined


def embeddings_from_turns(audio, sample_rate: int, turns, embed: Callable) -> dict:
    """{speaker: [float, ...]}: per speaker, the duration-weighted mean of embed(piece)
    over its longest turns of at least a second (until about ten minutes of speech), each
    turn cut into pieces of at most half a minute to bound memory. Matches how the
    pyannote run's centroids compare (cosine 0.97-0.98 for the main speakers on a 3 h
    title). A speaker with no turn that long gets no print."""
    import numpy as np
    by_speaker: dict[str, list] = {}
    for t in turns:
        if t["end"] - t["start"] >= MIN_PRINT_TURN_SECONDS:
            by_speaker.setdefault(t["speaker"], []).append(t)
    prints = {}
    for speaker, spans in by_speaker.items():
        total, acc, used = 0.0, None, 0.0
        for t in sorted(spans, key=lambda t: t["start"] - t["end"]):
            if used >= MAX_PRINT_SPEECH_SECONDS:
                break
            start = t["start"]
            while start < t["end"] and used < MAX_PRINT_SPEECH_SECONDS:
                end = min(t["end"], start + PRINT_PIECE_SECONDS)
                piece = audio[int(start * sample_rate):int(end * sample_rate)]
                start = end
                if len(piece) < sample_rate * 0.5:
                    continue
                vec = np.asarray(embed(piece), dtype="float64")
                weight = len(piece) / sample_rate
                acc = vec * weight if acc is None else acc + vec * weight
                total += weight
                used += weight
        if acc is not None and total > 0:
            prints[speaker] = [float(x) for x in acc / total]
    return prints


def _pyannote_embedder(use_gpu: bool):
    """A function numpy audio (16 kHz mono) -> embedding vector, from the embedding folder
    of the already downloaded community-1 snapshot; None when that isn't on this PC (it is
    never downloaded here: voice prints are a bonus, not worth a download)."""
    import numpy as np
    import torch
    from huggingface_hub import snapshot_download
    from pyannote.audio.pipelines.speaker_verification import PretrainedSpeakerEmbedding
    try:
        folder = snapshot_download(PYANNOTE_REPO, local_files_only=True)
    except Exception:
        return None
    device = torch.device("cuda" if use_gpu and torch.cuda.is_available() else "cpu")
    model = PretrainedSpeakerEmbedding(f"{folder}/embedding", device=device)

    def embed(piece):
        wave = torch.from_numpy(np.ascontiguousarray(piece, dtype="float32"))[None, None, :]
        return model(wave)[0]
    return embed


def diarize(audio_path: str, use_gpu: bool = False, on_progress=None) -> tuple[list[dict], dict]:
    """(turns, voice prints) for the whole file. Raises NemotronUnavailable with a plain
    sentence when a needed package or the model is missing, so the caller can fall back
    to pyannote; any other failure is raised as it is. The prints
    are {} when they can't be made (pyannote or its embedding model isn't on this PC, or
    the step fails): the turns alone are still a good result."""
    say = on_progress or (lambda frac, message: None)
    problem = packages_problem()
    if problem:
        raise NemotronUnavailable(problem)
    try:
        import librosa
        import torch
        from transformers import AutoModelForAudioFrameClassification, AutoProcessor
    except ImportError as exc:
        raise NemotronUnavailable(f"Nemotron speaker detection couldn't load its packages ({exc})") from exc
    local_only = model_offline.active()
    say(0.02, "Loading Nemotron speaker model...")
    try:
        processor = AutoProcessor.from_pretrained(MODEL_ID, local_files_only=local_only)
        # No device_map: it needs accelerate, which no requirements file installs.
        model = AutoModelForAudioFrameClassification.from_pretrained(
            MODEL_ID, local_files_only=local_only)
    except (OSError, ValueError, KeyError) as exc:
        # OSError: the model is missing, unreadable or can't be downloaded. ValueError or
        # KeyError: this transformers is too old to know the model. Either way Nemotron
        # can't run on this PC.
        raise NemotronUnavailable(f"The Nemotron model couldn't be loaded ({exc})") from exc
    model = model.to("cuda" if use_gpu and torch.cuda.is_available() else "cpu")
    say(0.1, "Detecting speakers (Nemotron)...")
    import audio_extract
    # An upload keeps its own container (source.m4a), which soundfile, librosa's reader,
    # can't open; the same ffmpeg decode pyannote's path uses makes it a wav first.
    with audio_extract.sndfile_readable(audio_path) as readable:
        audio, _ = librosa.load(readable, sr=SAMPLE_RATE, mono=True)
    inputs = processor(audio, sampling_rate=SAMPLE_RATE).to(model.device, dtype=model.dtype)
    with torch.inference_mode():
        logits = model(**inputs).logits
    segments = processor.extract_speaker_dict(logits, inputs.attention_mask)[0]
    # The same sigmoid extract_speaker_dict thresholds at 0.5, so each turn is
    # the run of frames where its speaker's probability is above that (a half-precision
    # model can differ by a frame at a turn edge, which barely moves a mean).
    probs = logits[0].float().sigmoid().cpu().numpy()
    extractor = processor.feature_extractor
    turns = turns_from_segments(segments, probs, extractor.hop_length / extractor.sampling_rate)
    # Freed before the embedding model loads so the two never share the GPU.
    del model, inputs, logits, probs
    if torch.cuda.is_available():
        torch.cuda.empty_cache()
    say(0.8, "Making voice prints...")
    try:
        embed = _pyannote_embedder(use_gpu)
        prints = embeddings_from_turns(audio, SAMPLE_RATE, turns, embed) if embed and turns else {}
    except Exception:
        prints = {}
    return turns, prints
