# SPDX-License-Identifier: Apache-2.0
# Copyright Contributors to the OpenTimelineIO project

"""CommandPost OTIO files must write DTD-valid FCPXML."""

from pathlib import Path
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET

import opentimelineio as otio
import pytest

from otio_fcpxml_adapter.fcpxml import write_to_string


FCPXMLKIT_DTD_DIR = Path("/Volumes/LNF-H10228/GitHub/FCPXMLKit/DTDs")
NTSC_RATES = {
    24000 / 1001: ("1001/24000s", "FFVideoFormat1080p2398"),
    30000 / 1001: ("1001/30000s", "FFVideoFormat1080p2997"),
    48000 / 1001: ("1001/48000s", "FFVideoFormat1080p4795"),
    60000 / 1001: ("1001/60000s", "FFVideoFormat1080p5994"),
}


def _rate(numerator, denominator):
    return numerator / denominator


def _range(start_frames, duration_frames, rate):
    return otio.opentime.TimeRange(
        start_time=otio.opentime.RationalTime(start_frames, rate),
        duration=otio.opentime.RationalTime(duration_frames, rate),
    )


def _external_clip(name, rate=24, frames=48, url=None, available_range=...):
    source_range = _range(0, frames, rate)
    if available_range is ...:
        available_range = source_range
    return otio.schema.Clip(
        name=name,
        media_reference=otio.schema.ExternalReference(
            target_url=url or "file:///tmp/{}.mov".format(name),
            available_range=available_range,
        ),
        source_range=source_range,
    )


def _timeline(name, *tracks):
    timeline = otio.schema.Timeline(name=name)
    for track in tracks:
        timeline.tracks.append(track)
    return timeline


def _video_track(*items):
    track = otio.schema.Track(name="Video", kind=otio.schema.TrackKind.Video)
    for item in items:
        track.append(item)
    return track


def _audio_track(*items):
    track = otio.schema.Track(name="Audio", kind=otio.schema.TrackKind.Audio)
    for item in items:
        track.append(item)
    return track


def _transition(rate, frames=12):
    offset = otio.opentime.RationalTime(frames, rate)
    return otio.schema.Transition(
        name="Cross Dissolve",
        transition_type=otio.schema.TransitionTypes.SMPTE_Dissolve,
        in_offset=offset,
        out_offset=offset,
    )


def _marker(name, start_frames, duration_frames, rate):
    return otio.schema.Marker(
        name=name,
        marked_range=_range(start_frames, duration_frames, rate),
    )


def _dtd_path(version="1.14"):
    return FCPXMLKIT_DTD_DIR / "FCPXMLv{}.dtd".format(version.replace(".", "_"))


def _xmllint(xml_string, version="1.14"):
    xmllint = shutil.which("xmllint")
    if not xmllint:
        pytest.skip("xmllint is required for DTD validation")
    dtd = _dtd_path(version)
    if not dtd.is_file():
        pytest.skip("FCPXML DTD is not available: {}".format(dtd))
    with tempfile.NamedTemporaryFile(
        "w", suffix=".fcpxml", delete=False, encoding="utf-8"
    ) as handle:
        handle.write(xml_string)
        temp_path = Path(handle.name)
    try:
        return subprocess.run(
            [xmllint, "--noout", "--dtdvalid", str(dtd), str(temp_path)],
            capture_output=True,
            text=True,
            check=False,
        )
    finally:
        temp_path.unlink(missing_ok=True)


def assert_dtd_valid(xml_string, version="1.14"):
    result = _xmllint(xml_string, version)
    assert result.returncode == 0, result.stderr


def _primary_spine(xml_string):
    return ET.fromstring(xml_string).find(".//sequence/spine")


def _direct_lanes(spine):
    return [child.get("lane") for child in list(spine) if child.get("lane") is not None]


@pytest.mark.parametrize("rate", sorted(NTSC_RATES))
def test_exact_ntsc_doubles_emit_frame_duration_and_fallback_format(rate):
    frame_duration, format_name = NTSC_RATES[rate]
    clip = _external_clip("Interview", rate=rate, frames=30, url="file:///tmp/interview.mov")
    xml_string = write_to_string(_timeline("NTSC", _video_track(clip)))
    assert_dtd_valid(xml_string)

    format_element = ET.fromstring(xml_string).find("./resources/format")
    assert format_element is not None
    assert format_element.get("frameDuration") == frame_duration
    assert format_element.get("name") == format_name
    assert format_element.get("width") == "1920"
    assert format_element.get("height") == "1080"
    assert format_element.get("name") != "FFVideoFormatRateUndefined"


def test_integer_24_keeps_existing_frame_duration_string():
    clip = _external_clip("Slate", rate=24.0, frames=24)
    xml_string = write_to_string(_timeline("24p", _video_track(clip)))
    assert_dtd_valid(xml_string)
    format_element = ET.fromstring(xml_string).find("./resources/format")
    assert format_element.get("frameDuration") == "25/600s"
    assert format_element.get("name") == "FFVideoFormat1080p24"
    assert format_element.get("width") == "1920"
    assert format_element.get("height") == "1080"


def test_legacy_2398_and_4795_keys_still_resolve():
    for rate, frame_duration, token in (
        (23.98, "1001/24000s", "2398"),
        (47.95, "1001/48000s", "4795"),
    ):
        clip = _external_clip("Legacy", rate=rate, frames=10)
        xml_string = write_to_string(_timeline("Legacy", _video_track(clip)))
        assert_dtd_valid(xml_string)
        format_element = ET.fromstring(xml_string).find("./resources/format")
        assert format_element.get("frameDuration") == frame_duration
        assert format_element.get("name") == "FFVideoFormat1080p{}".format(token)


def test_posix_target_url_is_percent_encoded_and_uris_are_left_alone():
    posix_clip = _external_clip(
        "BRoll",
        url="/Volumes/Fixture/B roll.mov",
    )
    file_clip = _external_clip(
        "Encoded",
        url="file:///Volumes/Fixture/Already%20Encoded.mov",
    )
    https_clip = _external_clip(
        "Remote",
        url="https://example.com/media/a b.mov",
    )
    xml_string = write_to_string(
        _timeline("Paths", _video_track(posix_clip, file_clip, https_clip))
    )
    assert_dtd_valid(xml_string)
    sources = [
        element.get("src")
        for element in ET.fromstring(xml_string).findall("./resources/asset/media-rep")
    ]
    assert "file:///Volumes/Fixture/B%20roll.mov" in sources
    assert "file:///Volumes/Fixture/Already%20Encoded.mov" in sources
    assert "https://example.com/media/a b.mov" in sources
    assert "/Volumes/Fixture/B roll.mov" not in sources


def test_title_with_empty_parameters_is_a_valid_title():
    clip = otio.schema.Clip(
        name="Lower Third",
        media_reference=otio.schema.GeneratorReference(
            name="Basic Title",
            generator_kind="fcpx.title",
            parameters={},
        ),
        source_range=_range(0, 48, 24),
    )
    xml_string = write_to_string(_timeline("Title", _video_track(clip)))
    assert_dtd_valid(xml_string)
    root = ET.fromstring(xml_string)
    title = root.find(".//title")
    effect = root.find("./resources/effect")
    assert title is not None
    assert title.find("./text") is not None
    assert title.find("./text-style-def") is not None
    assert effect is not None
    assert effect.get("id")
    assert effect.get("uid")
    assert effect.get("uid") != "fcpx.title"
    assert list(effect) == []


def test_non_title_generator_becomes_video_plus_effect_without_target_url():
    clip = otio.schema.Clip(
        name="Solid Color",
        media_reference=otio.schema.GeneratorReference(
            name="Solid",
            generator_kind="fcpx.generator",
            parameters={},
        ),
        source_range=_range(0, 24, 24),
    )
    xml_string = write_to_string(_timeline("Generator", _video_track(clip)))
    assert_dtd_valid(xml_string)
    root = ET.fromstring(xml_string)
    video = root.find(".//sequence/spine/clip/video")
    effect = root.find("./resources/effect")
    assert video is not None
    assert effect is not None
    assert video.get("ref") == effect.get("id")
    assert effect.get("uid")
    assert root.find("./resources/asset") is None


def test_split_av_does_not_put_lanes_on_the_primary_spine():
    rate = _rate(30000, 1001)
    picture = _external_clip("Picture", rate=rate, frames=90, url="file:///tmp/picture.mov")
    sound_a = _external_clip("Sound A", rate=rate, frames=48, url="/Volumes/Fixture/B roll.mov")
    sound_b = _external_clip("Sound B", rate=rate, frames=48, url="file:///tmp/sound-b.mov")
    xml_string = write_to_string(
        _timeline(
            "Split",
            _video_track(picture),
            _audio_track(sound_a, _transition(rate), sound_b),
        )
    )
    assert_dtd_valid(xml_string)
    root = ET.fromstring(xml_string)
    spine = root.find(".//sequence/spine")
    assert _direct_lanes(spine) == []
    nested = spine.find("./clip/spine")
    assert nested is not None
    assert nested.get("lane") == "-1"
    transition = nested.find("./transition")
    assert transition is not None
    assert transition.get("offset")
    assert transition.get("duration")
    assert transition.find("./filter-audio") is not None
    assert "B%20roll.mov" in xml_string
    assert 'lane="-1"' not in ET.tostring(spine, encoding="unicode").split(">", 1)[0]


def test_audio_only_transition_is_a_primary_story_item_with_audio_filter():
    dialogue_a = _external_clip("Dialogue A", url="file:///tmp/a.wav")
    dialogue_b = _external_clip("Dialogue B", url="file:///tmp/b.wav")
    xml_string = write_to_string(
        _timeline("Audio Only", _audio_track(dialogue_a, _transition(24), dialogue_b))
    )
    assert_dtd_valid(xml_string)
    spine = _primary_spine(xml_string)
    assert _direct_lanes(spine) == []
    transition = spine.find("./transition")
    assert transition is not None
    assert transition.get("offset")
    assert transition.get("duration")
    assert transition.find("./filter-audio") is not None
    assert transition.find("./filter-video") is None
    assert spine.find("./clip/audio") is not None


def test_markers_stills_and_control_characters_validate():
    rate = 24
    clip = _external_clip("Take\x01One\x0b", rate=rate, frames=48, url="/Volumes/Fixture/Still Image.png")
    clip.media_reference.available_range = None
    clip.markers.append(_marker("Point", 10, 0, rate))
    clip.markers.append(_marker("Early\x07", -10, 20, rate))
    timeline = _timeline("Markers", _video_track(clip))
    timeline.tracks.markers.append(_marker("Stack\x08Mark", 24, 0, rate))

    xml_string = write_to_string(timeline)
    assert_dtd_valid(xml_string)
    for illegal in range(0x00, 0x09):
        assert chr(illegal) not in xml_string
    assert "\x0b" not in xml_string
    assert "\x0c" not in xml_string
    for illegal in range(0x0E, 0x20):
        assert chr(illegal) not in xml_string

    root = ET.fromstring(xml_string)
    assert "file:///Volumes/Fixture/Still%20Image.png" in xml_string
    clip_element = root.find(".//sequence/spine/clip")
    assert clip_element is not None
    assert clip_element.get("name") == "TakeOne"
    markers = clip_element.findall("./marker")
    assert len(markers) == 3
    point = next(marker for marker in markers if marker.get("value") == "Point")
    early = next(marker for marker in markers if marker.get("value") == "Early")
    stack = next(marker for marker in markers if marker.get("value") == "StackMark")
    assert point.get("start") == "5/12s"
    assert point.get("duration") == "0s"
    assert early.get("start") == "0s"
    assert not early.get("duration").startswith("-")
    assert stack.get("start") == "1s"
    assert stack.get("duration") == "0s"
    video = clip_element.find("./video")
    assert video is not None
    assert list(clip_element).index(video) < list(clip_element).index(markers[0])
    format_element = root.find("./resources/format")
    assert format_element.get("frameDuration")
    assert format_element.get("width") == "1920"
    assert format_element.get("height") == "1080"


def test_planted_dtd_violation_fails_xmllint():
    planted = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE fcpxml>
<fcpxml version="1.14">
    <resources>
        <format id="r1" name="FFVideoFormat1080p24" frameDuration="100/2400s" width="1920" height="1080"/>
        <asset id="r2" name="Clip" start="0s" duration="1s" hasVideo="1" format="r1" hasAudio="0">
            <media-rep kind="original-media" src="file:///tmp/clip.mov"/>
        </asset>
    </resources>
    <project name="Planted">
        <sequence format="r1" duration="1s" tcStart="0s" tcFormat="NDF">
            <spine>
                <clip name="Clip" offset="0s" duration="1s">
                    <marker start="0s" duration="0s" value="Too soon"/>
                    <video ref="r2" offset="0s" duration="1s"/>
                </clip>
            </spine>
        </sequence>
    </project>
</fcpxml>
"""
    result = _xmllint(planted, "1.14")
    assert result.returncode != 0
    assert "validity error" in result.stderr
