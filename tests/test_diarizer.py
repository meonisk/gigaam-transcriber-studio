from gigaam_transcriber.core.diarizer import SpeakerTurn, assign_speakers
from gigaam_transcriber.core.pipeline import transcript_text
from gigaam_transcriber.core.converter import converted_wav_name


def test_assigns_speaker_with_largest_overlap():
    segments = [{"start": 0.0, "end": 5.0, "text": "Привет"}, {"start": 5.0, "end": 6.0, "text": "Ага"}]
    # The first segment touches cluster 0 for 1 s and cluster 1 for 4 s.
    turns = [SpeakerTurn(0.0, 1.0, 0), SpeakerTurn(1.0, 5.0, 1), SpeakerTurn(5.0, 6.0, 0)]

    result = assign_speakers(segments, turns)

    assert [item["speaker"] for item in result] == ["Говорящий 1", "Говорящий 2"]
    assert "speaker" not in segments[0]


def test_transcript_groups_consecutive_segments_by_speaker():
    segments = [
        {"speaker": "Говорящий 1", "text": "Добрый день."},
        {"speaker": "Говорящий 1", "text": "Начнём."},
        {"speaker": "Говорящий 2", "text": "Да."},
    ]

    assert transcript_text(segments) == (
        "Говорящий 1: Добрый день. Начнём.\n"
        "Говорящий 2: Да.\n"
    )


def test_intermediate_wav_name_is_stable_ascii():
    path = __import__("pathlib").Path("C:/Записи/Разговор с командой.mp4")
    name = converted_wav_name(path)
    assert name.startswith("audio_") and name.endswith(".wav")
    assert name.isascii()
    assert name == converted_wav_name(path)


def test_speaker_numbers_are_dense_and_ordered_by_first_appearance():
    from gigaam_transcriber.core.diarizer import renumber_speakers

    turns = [SpeakerTurn(0.0, 1.0, 9), SpeakerTurn(1.0, 2.0, 3), SpeakerTurn(2.0, 3.0, 9)]

    assert [turn.speaker for turn in renumber_speakers(turns)] == [0, 1, 0]


def test_assign_speakers_labels_start_from_one():
    segments = [{"start": 0.0, "end": 1.0, "text": "раз"}, {"start": 1.0, "end": 2.0, "text": "два"}]
    turns = [SpeakerTurn(0.0, 1.0, 7), SpeakerTurn(1.0, 2.0, 2)]

    labels = [item["speaker"] for item in assign_speakers(segments, turns)]

    assert labels == ["Говорящий 1", "Говорящий 2"]


def test_artefact_path_keeps_dots_in_the_source_name():
    from pathlib import Path

    from gigaam_transcriber.core.cache import artefact_path, transcript_json_path

    stem = Path("out") / "След (zaycev.net)_gigaam"

    assert artefact_path(stem, ".txt").name == "След (zaycev.net)_gigaam.txt"
    assert transcript_json_path(stem).name == "След (zaycev.net)_gigaam.json"


def test_numbering_ignores_voices_that_never_reach_the_transcript():
    segments = [{"start": 20.0, "end": 30.0, "text": "речь"}]
    # Cluster 0 only speaks during the intro, where the ASR produced nothing.
    turns = [SpeakerTurn(0.0, 10.0, 0), SpeakerTurn(20.0, 30.0, 1)]

    item = assign_speakers(segments, turns)[0]

    assert item["speaker_id"] == 0
    assert item["speaker"] == "Говорящий 1"
