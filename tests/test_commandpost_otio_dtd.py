# SPDX-License-Identifier: Apache-2.0
# Copyright Contributors to the OpenTimelineIO project

"""CommandPost OTIO files must write DTD-valid FCPXML."""

from fractions import Fraction
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from unittest import mock
import xml.etree.ElementTree as ET

import opentimelineio as otio
import pytest

from otio_fcpxml_adapter.fcpxml import (
    _reorder_fcpx_children,
    read_from_string,
    write_to_string,
)


DTD_DIR = Path(
    os.environ.get("FCPXML_DTD_DIR")
    or (Path(__file__).resolve().parent / "sample_data" / "DTDs")
)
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
    return DTD_DIR / "FCPXMLv{}.dtd".format(version.replace(".", "_"))


def _xmllint_available(version="1.14"):
    return shutil.which("xmllint") is not None and _dtd_path(version).is_file()


def _xmllint(xml_string, version="1.14"):
    """Validate ``xml_string``. Return None when xmllint or the DTD is absent."""

    xmllint = shutil.which("xmllint")
    dtd = _dtd_path(version)
    if not xmllint or not dtd.is_file():
        return None
    with tempfile.NamedTemporaryFile(
        "w", suffix=".fcpxml", delete=False, encoding="utf-8"
    ) as handle:
        handle.write(xml_string)
        temp_path = Path(handle.name)
    try:
        return subprocess.run(
            [xmllint, "--noout", "--dtdvalid", dtd.resolve().as_uri(), str(temp_path)],
            capture_output=True,
            text=True,
            check=False,
        )
    finally:
        temp_path.unlink(missing_ok=True)


def assert_dtd_valid(*xml_strings, version="1.14"):
    """Validate each document last, after a test's semantic assertions.

    Skips visibly when xmllint or the DTD is missing. Call it only once all
    other assertions in the test have run.
    """

    if not _xmllint_available(version):
        pytest.skip("xmllint or FCPXML DTD unavailable for DTD validation")
    for xml_string in xml_strings:
        result = _xmllint(xml_string, version)
        assert result is not None
        assert result.returncode == 0, result.stderr


def _fcpx_seconds(value):
    text = value[:-1] if value.endswith("s") else value
    if "/" in text:
        numerator, denominator = text.split("/", 1)
        return Fraction(int(numerator), int(denominator))
    return Fraction(text)


def _assert_primary_contiguous(spine):
    cursor = Fraction(0, 1)
    primaries = [child for child in list(spine) if child.tag != "transition"]
    assert primaries
    for child in primaries:
        offset = _fcpx_seconds(child.get("offset", "0s"))
        duration = _fcpx_seconds(child.get("duration", "0s"))
        assert offset >= 0
        assert offset == cursor
        cursor += duration


def _primary_spine(xml_string):
    return ET.fromstring(xml_string).find(".//sequence/spine")


def _direct_lanes(spine):
    return [child.get("lane") for child in list(spine) if child.get("lane") is not None]


@pytest.mark.parametrize("rate", sorted(NTSC_RATES))
def test_exact_ntsc_doubles_emit_frame_duration_and_fallback_format(rate):
    frame_duration, format_name = NTSC_RATES[rate]
    clip = _external_clip("Interview", rate=rate, frames=30, url="file:///tmp/interview.mov")
    xml_string = write_to_string(_timeline("NTSC", _video_track(clip)))

    format_element = ET.fromstring(xml_string).find("./resources/format")
    assert format_element is not None
    assert format_element.get("frameDuration") == frame_duration
    assert format_element.get("name") == format_name
    assert format_element.get("width") == "1920"
    assert format_element.get("height") == "1080"
    assert format_element.get("name") != "FFVideoFormatRateUndefined"
    assert_dtd_valid(xml_string)


def test_integer_24_keeps_existing_frame_duration_string():
    clip = _external_clip("Slate", rate=24.0, frames=24)
    xml_string = write_to_string(_timeline("24p", _video_track(clip)))
    format_element = ET.fromstring(xml_string).find("./resources/format")
    assert format_element.get("frameDuration") == "25/600s"
    assert format_element.get("name") == "FFVideoFormat1080p24"
    assert format_element.get("width") == "1920"
    assert format_element.get("height") == "1080"
    assert_dtd_valid(xml_string)


def test_legacy_2398_and_4795_keys_still_resolve():
    documents = []
    for rate, frame_duration, token in (
        (23.98, "1001/24000s", "2398"),
        (47.95, "1001/48000s", "4795"),
    ):
        clip = _external_clip("Legacy", rate=rate, frames=10)
        xml_string = write_to_string(_timeline("Legacy", _video_track(clip)))
        format_element = ET.fromstring(xml_string).find("./resources/format")
        assert format_element.get("frameDuration") == frame_duration
        assert format_element.get("name") == "FFVideoFormat1080p{}".format(token)
        documents.append(xml_string)
    assert_dtd_valid(*documents)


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
    sources = [
        element.get("src")
        for element in ET.fromstring(xml_string).findall("./resources/asset/media-rep")
    ]
    assert "file:///Volumes/Fixture/B%20roll.mov" in sources
    assert "file:///Volumes/Fixture/Already%20Encoded.mov" in sources
    assert "https://example.com/media/a b.mov" in sources
    assert "/Volumes/Fixture/B roll.mov" not in sources
    assert_dtd_valid(xml_string)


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
    assert_dtd_valid(xml_string)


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
    root = ET.fromstring(xml_string)
    video = root.find(".//sequence/spine/clip/video")
    effect = root.find("./resources/effect")
    assert video is not None
    assert effect is not None
    assert video.get("ref") == effect.get("id")
    assert effect.get("uid")
    assert root.find("./resources/asset") is None
    assert_dtd_valid(xml_string)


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
    assert_dtd_valid(xml_string)


def test_audio_only_transition_is_a_primary_story_item_with_audio_filter():
    dialogue_a = _external_clip("Dialogue A", url="file:///tmp/a.wav")
    dialogue_b = _external_clip("Dialogue B", url="file:///tmp/b.wav")
    xml_string = write_to_string(
        _timeline("Audio Only", _audio_track(dialogue_a, _transition(24), dialogue_b))
    )
    spine = _primary_spine(xml_string)
    assert _direct_lanes(spine) == []
    transition = spine.find("./transition")
    assert transition is not None
    assert transition.get("offset")
    assert transition.get("duration")
    assert transition.find("./filter-audio") is not None
    assert transition.find("./filter-video") is None
    assert spine.find("./clip/audio") is not None
    assert_dtd_valid(xml_string)


def test_markers_stills_and_control_characters_validate():
    rate = 24
    clip = _external_clip("Take\x01One\x0b", rate=rate, frames=48, url="/Volumes/Fixture/Still Image.png")
    clip.media_reference.available_range = None
    clip.markers.append(_marker("Point", 10, 0, rate))
    clip.markers.append(_marker("Early\x07", -10, 20, rate))
    timeline = _timeline("Markers", _video_track(clip))
    timeline.tracks.markers.append(_marker("Stack\x08Mark", 24, 0, rate))

    xml_string = write_to_string(timeline)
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
    assert_dtd_valid(xml_string)


def test_planted_dtd_violation_fails_xmllint():
    if not _xmllint_available("1.14"):
        pytest.skip("xmllint and the bundled FCPXML 1.14 DTD are required")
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
    assert result is not None
    assert result.returncode != 0
    assert "validity error" in result.stderr


def _gap(frames, rate=24):
    return otio.schema.Gap(source_range=_range(0, frames, rate))


def _first_timeline(obj):
    if isinstance(obj, otio.schema.Timeline):
        return obj
    timelines = list(obj.find_children(descended_from_type=otio.schema.Timeline))
    assert timelines
    return timelines[0]


def test_nested_spine_offsets_roundtrip_the_leading_gap():
    rate = 24
    video = _external_clip("V1", rate=rate, frames=240, url="file:///tmp/v1.mov")
    video.source_range = _range(240, 240, rate)
    video.media_reference.available_range = _range(0, 720, rate)
    audio = _audio_track(
        _gap(24, rate),
        _external_clip("A1", rate=rate, frames=48, url="file:///tmp/a1.mov"),
        _transition(rate, 12),
        _external_clip("A2", rate=rate, frames=48, url="file:///tmp/a2.mov"),
    )
    xml_string = write_to_string(_timeline("Probe1", _video_track(video), audio))
    nested = ET.fromstring(xml_string).find(".//sequence/spine/clip/spine")
    assert nested is not None
    assert nested.get("lane") == "-1"
    a1 = nested.find("./clip[@name='A1']")
    a2 = nested.find("./clip[@name='A2']")
    transition = nested.find("./transition")
    assert a1 is not None and a2 is not None and transition is not None
    assert _fcpx_seconds(a1.get("offset")) == 0
    assert _fcpx_seconds(nested.get("offset")) > 0
    assert _fcpx_seconds(transition.get("offset")) >= 0
    assert _fcpx_seconds(a2.get("offset")) > 0
    roundtrip = _first_timeline(read_from_string(xml_string))
    heard = next(track for track in roundtrip.tracks if track.kind == otio.schema.TrackKind.Audio)
    assert isinstance(heard[0], otio.schema.Gap)
    assert abs(heard[0].duration().to_seconds() - 1.0) < 0.02
    assert_dtd_valid(xml_string)


def test_disjoint_audio_segments_stay_separate():
    rate = 24
    video = _external_clip("V1", rate=rate, frames=240)
    audio = _audio_track(
        _external_clip("A1", frames=48),
        _external_clip("A2", frames=48),
        _gap(48, rate),
        _external_clip("A3", frames=48),
        _external_clip("A4", frames=48),
    )
    xml_string = write_to_string(_timeline("Probe2", _video_track(video), audio))
    spines = ET.fromstring(xml_string).findall(".//sequence/spine/clip/spine")
    assert len(spines) == 2
    assert [child.get("name") for child in spines[0] if child.tag == "clip"] == ["A1", "A2"]
    assert [child.get("name") for child in spines[1] if child.tag == "clip"] == ["A3", "A4"]
    assert _fcpx_seconds(spines[0].find("./clip[@name='A1']").get("offset")) == 0
    assert _fcpx_seconds(spines[1].find("./clip[@name='A3']").get("offset")) == 0
    assert spines[0].find("./gap") is None
    assert_dtd_valid(xml_string)


def test_primary_spine_bridges_the_hole_before_connected_audio():
    video = _external_clip("V1", frames=48)
    audio = _audio_track(_gap(120), _external_clip("A2", frames=48))
    xml_string = write_to_string(_timeline("Probe3", _video_track(video), audio))
    spine = _primary_spine(xml_string)
    _assert_primary_contiguous(spine)
    assert _fcpx_seconds(spine[0].get("offset")) == 0
    assert spine.find(".//clip[@name='A2']") is not None
    assert_dtd_valid(xml_string)


def test_empty_primary_track_is_bridged_from_zero():
    video = otio.schema.Track(name="Video", kind=otio.schema.TrackKind.Video)
    audio = _audio_track(_gap(48), _external_clip("A1", frames=48))
    xml_string = write_to_string(_timeline("Probe4", video, audio))
    spine = _primary_spine(xml_string)
    _assert_primary_contiguous(spine)
    assert _fcpx_seconds(spine[0].get("offset")) == 0
    assert_dtd_valid(xml_string)


def test_stack_markers_outside_the_timeline_do_not_grow_the_spine():
    clip = _external_clip("Picture", frames=48)
    timeline = _timeline("Probe5", _video_track(clip))
    timeline.tracks.markers.append(_marker("Before", -10, 0, 24))
    timeline.tracks.markers.append(_marker("End", 48, 0, 24))
    timeline.tracks.markers.append(_marker("After", 100, 0, 24))
    xml_string = write_to_string(timeline)
    root = ET.fromstring(xml_string)
    spine = root.find(".//sequence/spine")
    sequence = root.find(".//sequence")
    assert _fcpx_seconds(sequence.get("duration")) == 2
    assert spine.find("./gap") is None
    assert all(_fcpx_seconds(child.get("offset", "0s")) >= 0 for child in spine)
    markers = spine.find("./clip").findall("./marker")
    assert {marker.get("value") for marker in markers} == {"Before", "End", "After"}
    assert all(_fcpx_seconds(marker.get("start")) >= 0 for marker in markers)
    assert all(_fcpx_seconds(marker.get("start")) <= 2 for marker in markers)
    assert_dtd_valid(xml_string)


def test_probed_frame_size_keeps_real_dimensions_and_rate_token():
    cases = (
        (b"3840x2160\n", 30000 / 1001, "FFVideoFormat3840x2160p2997", "1001/30000s", "3840", "2160"),
        (b"1280x720\n", 25, "FFVideoFormat1280x720p25", "1/25s", "1280", "720"),
    )
    documents = []
    for payload, rate, name, frame_duration, width, height in cases:
        with mock.patch("os.path.exists", return_value=True), mock.patch(
            "subprocess.check_output", return_value=payload
        ):
            clip = _external_clip("Media", rate=rate, frames=10, url="file:///tmp/real.mov")
            xml_string = write_to_string(_timeline("Probed", _video_track(clip)))
        format_element = ET.fromstring(xml_string).find("./resources/format")
        assert format_element.get("name") == name
        assert format_element.get("frameDuration") == frame_duration
        assert format_element.get("width") == width
        assert format_element.get("height") == height
        assert "29.97002997002997" not in format_element.get("name")
        documents.append(xml_string)
    assert_dtd_valid(*documents)


def test_v13_adjust_color_orders_before_markers_and_filters():
    clip = ET.fromstring(
        """
        <clip name="Legacy" offset="0s" duration="1s">
            <marker start="0s" duration="0s" value="Mark"/>
            <filter-video ref="r3" name="Grade"/>
            <adjust-color/>
            <video ref="r2" offset="0s" duration="1s"/>
        </clip>
        """
    )
    _reorder_fcpx_children(clip, "1.3")
    assert [child.tag for child in clip] == ["adjust-color", "video", "marker", "filter-video"]

    fcpxml = ET.Element("fcpxml", {"version": "1.3"})
    project = ET.SubElement(fcpxml, "project", {"name": "Legacy"})
    resources = ET.SubElement(project, "resources")
    ET.SubElement(
        resources,
        "format",
        {
            "id": "r1",
            "name": "FFVideoFormat1080p24",
            "frameDuration": "100/2400s",
            "width": "1920",
            "height": "1080",
        },
    )
    ET.SubElement(
        resources,
        "asset",
        {
            "id": "r2",
            "name": "Clip",
            "src": "file:///tmp/clip.mov",
            "start": "0s",
            "duration": "1s",
            "hasVideo": "1",
            "format": "r1",
        },
    )
    ET.SubElement(resources, "effect", {"id": "r3", "name": "Grade", "uid": "FFGrade"})
    sequence = ET.SubElement(
        project,
        "sequence",
        {"format": "r1", "duration": "1s", "tcStart": "0s", "tcFormat": "NDF"},
    )
    ET.SubElement(sequence, "spine").append(clip)
    xml_string = '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE fcpxml>\n' + ET.tostring(
        fcpxml, encoding="unicode"
    )
    assert_dtd_valid(xml_string, version="1.3")


def test_xml_noncharacters_are_stripped():
    clip = _external_clip("Bad\ufffe\uffffChar", frames=24)
    xml_string = write_to_string(_timeline("Nonchar", _video_track(clip)))
    assert "\ufffe" not in xml_string
    assert "\uffff" not in xml_string
    assert ET.fromstring(xml_string).find(".//sequence/spine/clip").get("name") == "BadChar"
    assert_dtd_valid(xml_string)


def test_generator_nonzero_start_is_on_the_clip_and_video():
    clip = otio.schema.Clip(
        name="GenStart",
        media_reference=otio.schema.GeneratorReference(
            name="Solid",
            generator_kind="fcpx.generator",
            parameters={},
        ),
        source_range=_range(24, 48, 24),
    )
    clip.markers.append(_marker("Inside", 30, 0, 24))
    xml_string = write_to_string(_timeline("GeneratorStart", _video_track(clip)))
    element = ET.fromstring(xml_string).find(".//sequence/spine/clip")
    video = element.find("./video")
    assert element.get("start") == "1s"
    assert video.get("offset") == "1s"
    assert video.get("start") == "1s"
    assert element.find("./marker") is not None
    assert_dtd_valid(xml_string)


def test_boundary_transition_offset_is_clamped_to_zero():
    picture = _external_clip("After", frames=48)
    xml_string = write_to_string(_timeline("Lead", _video_track(_transition(24), picture)))
    transition = _primary_spine(xml_string).find("./transition")
    assert transition is not None
    assert _fcpx_seconds(transition.get("offset")) == 0

    video = _external_clip("V", frames=96)
    connected = write_to_string(
        _timeline(
            "LeadAudio",
            _video_track(video),
            _audio_track(_transition(24), _external_clip("A", frames=48)),
        )
    )
    connected_transition = ET.fromstring(connected).find(".//transition")
    assert connected_transition is not None
    assert _fcpx_seconds(connected_transition.get("offset")) >= 0
    assert_dtd_valid(xml_string, connected)


def test_file_uris_with_one_slash_or_spaces_are_normalized():
    single = _external_clip("Single", url="file:/Volumes/Fixture/SingleSlash.mov")
    spaced = _external_clip("Spaced", url="file:///Volumes/Fixture/Has Space.mov")
    encoded = _external_clip("Encoded", url="file:///Volumes/Fixture/Already%20Encoded.mov")
    xml_string = write_to_string(_timeline("Uris", _video_track(single, spaced, encoded)))
    sources = [
        element.get("src")
        for element in ET.fromstring(xml_string).findall("./resources/asset/media-rep")
    ]
    assert "file:///Volumes/Fixture/SingleSlash.mov" in sources
    assert "file:///Volumes/Fixture/Has%20Space.mov" in sources
    assert "file:///Volumes/Fixture/Already%20Encoded.mov" in sources
    assert "file%3A" not in xml_string
    assert "Has Space" not in xml_string
    assert_dtd_valid(xml_string)


def test_shared_asset_is_marked_for_video_and_audio():
    url = "/Volumes/Fixture/Shared.mov"
    xml_string = write_to_string(
        _timeline(
            "Shared",
            _video_track(_external_clip("Picture", url=url)),
            _audio_track(_external_clip("Sound", url=url)),
        )
    )
    assets = ET.fromstring(xml_string).findall("./resources/asset")
    assert len(assets) == 1
    assert assets[0].get("hasVideo") == "1"
    assert assets[0].get("hasAudio") == "1"
    assert_dtd_valid(xml_string)


SAMPLE_DIR = Path(__file__).resolve().parent / "sample_data"


def _timelines(obj):
    if isinstance(obj, otio.schema.Timeline):
        return [obj]
    return list(obj.find_children(descended_from_type=otio.schema.Timeline))


def _primary_video(timeline):
    return next(
        (track for track in timeline.tracks if track.kind == otio.schema.TrackKind.Video),
        None,
    )


def _gap_count(track):
    return sum(isinstance(item, otio.schema.Gap) for item in track)


def _direct_spine_gaps(xml_string):
    root = ET.fromstring(xml_string)
    return [
        sum(child.tag == "gap" for child in list(sequence.find("./spine") or []))
        for sequence in root.findall(".//sequence")
        if sequence.find("./spine") is not None
    ]


@pytest.mark.parametrize(
    ("filename", "item_counts"),
    (
        ("fcpx_project.fcpxml", (20,)),
        ("fcpx_event.fcpxml", (20, 20)),
        ("fcpx_library.fcpxml", (20, 20)),
        ("puma_director_selects.v1.8.fcpxml", (65,)),
    ),
)
def test_roundtrip_does_not_invent_primary_gaps(filename, item_counts):
    path = SAMPLE_DIR / filename
    original_xml = path.read_text(encoding="utf-8")
    version = ET.fromstring(original_xml).get("version")
    original = read_from_string(original_xml)
    original_tracks = [track for track in (_primary_video(timeline) for timeline in _timelines(original)) if track is not None]
    assert tuple(len(list(track)) for track in original_tracks) == item_counts
    original_gaps = tuple(_gap_count(track) for track in original_tracks)
    original_durations = tuple(track.duration().to_seconds() for track in original_tracks)

    rewritten = write_to_string(original, fcpxml_version=version)
    roundtrip = read_from_string(rewritten)
    roundtrip_tracks = [track for track in (_primary_video(timeline) for timeline in _timelines(roundtrip)) if track is not None]
    assert tuple(len(list(track)) for track in roundtrip_tracks) == item_counts
    assert tuple(_gap_count(track) for track in roundtrip_tracks) == original_gaps
    for before, after in zip(original_durations, (track.duration().to_seconds() for track in roundtrip_tracks)):
        assert abs(after - before) < 1e-4
    # FCP stores some gaps as timing holes. The writer emits one <gap> per OTIO
    # gap, so a fabricated timeline gap would push a spine past that count.
    assert max(_direct_spine_gaps(rewritten) or [0]) <= max(original_gaps)


def test_multiclip_audio_past_the_primary_end_extends_the_spine():
    rate = 24
    video = _external_clip("V1", rate=rate, frames=48)
    audio = _audio_track(
        _gap(120, rate),
        _external_clip("A1", rate=rate, frames=48),
        _external_clip("A2", rate=rate, frames=48),
    )
    xml_string = write_to_string(_timeline("PastEndMulti", _video_track(video), audio))
    spine = _primary_spine(xml_string)
    _assert_primary_contiguous(spine)
    picture = spine.find("./clip[@name='V1']")
    assert picture is not None
    assert picture.find("./spine") is None
    assert _fcpx_seconds(picture.get("duration")) == 2
    anchor = next(child for child in spine if child.tag == "gap" and child.find("./spine") is not None)
    assert _fcpx_seconds(anchor.get("offset")) == 5
    nested = anchor.find("./spine")
    assert nested.get("lane") == "-1"
    assert _fcpx_seconds(nested.get("offset")) == 0
    assert [child.get("name") for child in nested if child.tag == "clip"] == ["A1", "A2"]
    sequence = ET.fromstring(xml_string).find(".//sequence")
    assert _fcpx_seconds(sequence.get("duration")) == 9

    roundtrip = _first_timeline(read_from_string(xml_string))
    heard = next(track for track in roundtrip.tracks if track.kind == otio.schema.TrackKind.Audio)
    assert isinstance(heard[0], otio.schema.Gap)
    assert [item.name for item in heard[1:]] == ["A1", "A2"]
    assert [round(item.duration().to_seconds(), 3) for item in heard] == [5.0, 2.0, 2.0]
    picture_track = next(track for track in roundtrip.tracks if track.kind == otio.schema.TrackKind.Video)
    assert picture_track[0].name == "V1"
    assert abs(picture_track[0].duration().to_seconds() - 2.0) < 0.02
    assert abs(roundtrip.duration().to_seconds() - 9.0) < 0.02
    assert_dtd_valid(xml_string)


def _negative_primary_offsets(xml_string):
    root = ET.fromstring(xml_string)
    found = []
    for sequence in root.findall(".//sequence"):
        spine = sequence.find("./spine")
        if spine is None:
            continue
        for child in list(spine):
            if child.get("lane") is not None:
                continue
            offset = child.get("offset", "0s")
            if offset.startswith("-"):
                found.append(offset)
    return found


def _roundtrip_xml(path):
    original_xml = path.read_text(encoding="utf-8")
    version = ET.fromstring(original_xml).get("version")
    original = read_from_string(original_xml)
    rewritten = write_to_string(original, fcpxml_version=version)
    return original, rewritten, read_from_string(rewritten)


def test_pause_fest_roundtrip_keeps_primary_duration():
    path = SAMPLE_DIR / "pause_fest_2020.v1.8.fcpxml"
    original, rewritten, roundtrip = _roundtrip_xml(path)
    before = _primary_video(_timelines(original)[0])
    after = _primary_video(_timelines(roundtrip)[0])
    assert len(list(before)) == 5
    assert _gap_count(before) == 0
    assert abs(before.duration().to_seconds() - 75.84) < 1e-4
    assert len(list(after)) == 5
    assert _gap_count(after) == 0
    assert abs(after.duration().to_seconds() - 75.84) < 1e-4
    assert _negative_primary_offsets(rewritten) == []


def test_rebooted_roundtrip_keeps_five_spine_gaps():
    path = SAMPLE_DIR / "rebooted_edit_1.v1.8.fcpxml"
    original, rewritten, roundtrip = _roundtrip_xml(path)
    before = _primary_video(_timelines(original)[0])
    after = _primary_video(_timelines(roundtrip)[0])
    assert _gap_count(before) == 5
    assert abs(before.duration().to_seconds() - 824.2643) < 1e-4
    # A 1s negative gap was the regression. Ignore sub-frame dust from rate conversion.
    substantial = [
        item for item in after
        if isinstance(item, otio.schema.Gap) and item.duration().to_seconds() > 1e-3
    ]
    assert len(substantial) == 5
    assert abs(after.duration().to_seconds() - 824.2643) < 1e-4
    assert _negative_primary_offsets(rewritten) == []


def test_bullfrog_roundtrip_keeps_scramble_timelines():
    path = SAMPLE_DIR / "LNFJ10754_Bullfrog_4Cyte_v1.11.fcpxml"
    original, rewritten, roundtrip = _roundtrip_xml(path)
    before_timelines = _timelines(original)
    after_timelines = _timelines(roundtrip)
    for index in (6, 26):
        before = _primary_video(before_timelines[index])
        after = _primary_video(after_timelines[index])
        assert len(list(before)) == 9
        assert abs(before.duration().to_seconds() - 61.36) < 1e-4
        assert len(list(after)) == 9
        assert abs(after.duration().to_seconds() - 61.36) < 1e-4
    assert _negative_primary_offsets(rewritten) == []


def test_leading_secondary_transition_does_not_shift_the_primary():
    rate = 24
    video = _external_clip("V1", rate=rate, frames=48)
    audio = _audio_track(
        _transition(rate, 12),
        _external_clip("A1", rate=rate, frames=48),
    )
    xml_string = write_to_string(_timeline("LeadSecondary", _video_track(video), audio))
    spine = _primary_spine(xml_string)
    assert _negative_primary_offsets(xml_string) == []
    assert spine.find("./gap") is None
    assert _fcpx_seconds(spine.find("./clip[@name='V1']").get("offset")) == 0
    assert _fcpx_seconds(spine.find("./clip[@name='V1']").get("duration")) == 2
    assert spine.find("./clip[@name='V1']/spine") is not None
    roundtrip = _first_timeline(read_from_string(xml_string))
    picture = next(track for track in roundtrip.tracks if track.kind == otio.schema.TrackKind.Video)
    assert len(list(picture)) == 1
    assert abs(picture.duration().to_seconds() - 2.0) < 0.02
    assert_dtd_valid(xml_string)


def test_past_end_leading_transition_does_not_overlap_primary():
    rate = 24
    video = _external_clip("V1", rate=rate, frames=115)
    audio = _audio_track(
        _gap(120, rate),
        _transition(rate, 12),
        _external_clip("A1", rate=rate, frames=48),
        _external_clip("A2", rate=rate, frames=48),
    )
    xml_string = write_to_string(_timeline("PastEndFade", _video_track(video), audio))
    spine = _primary_spine(xml_string)
    _assert_primary_contiguous(spine)
    assert _negative_primary_offsets(xml_string) == []
    picture = spine.find("./clip[@name='V1']")
    picture_end = _fcpx_seconds(picture.get("offset")) + _fcpx_seconds(picture.get("duration"))
    assert picture_end == Fraction(115, 24)
    anchor = next(child for child in spine if child.tag == "gap" and child.find("./spine") is not None)
    assert _fcpx_seconds(anchor.get("offset")) >= picture_end
    roundtrip = _first_timeline(read_from_string(xml_string))
    picture_track = next(track for track in roundtrip.tracks if track.kind == otio.schema.TrackKind.Video)
    assert picture_track[0].name == "V1"
    assert abs(picture_track[0].duration().to_seconds() - (115 / 24)) < 0.02
    heard = next(track for track in roundtrip.tracks if track.kind == otio.schema.TrackKind.Audio)
    assert any(isinstance(item, otio.schema.Transition) for item in heard)
    assert [item.name for item in heard if isinstance(item, otio.schema.Clip)] == ["A1", "A2"]
    assert abs(heard.duration().to_seconds() - 9.0) < 0.05
    assert_dtd_valid(xml_string)


def test_nested_marker_does_not_leak_a_primary_gap():
    rate = 24
    compound = otio.schema.Stack(
        name="EmptyMarkedCompound",
        source_range=_range(0, 0, rate),
    )
    compound.metadata["fcpx"] = {
        "container": "ref-clip",
        "story": {"attrs": {"name": "EmptyMarkedCompound", "offset": "3600s"}},
        "media": {"attrs": {"name": "EmptyMarkedCompound"}},
    }
    compound.markers.append(_marker("Inner", 0, 0, rate))
    timeline = _timeline(
        "MarkerLeak",
        _video_track(compound, _external_clip("AfterCompound", rate=rate, frames=48)),
    )
    timeline.metadata["fcpx"] = {"sequence": {"attrs": {"tcStart": "3600s", "tcFormat": "NDF"}}}
    xml_string = write_to_string(timeline)
    outer = ET.fromstring(xml_string).find("./project/sequence/spine")
    assert outer is not None
    assert [child.tag for child in list(outer)] == ["ref-clip", "clip"]
    assert outer.find("./gap") is None
    assert _negative_primary_offsets(xml_string) == []
    assert outer.find("./ref-clip").get("offset") == "3600s"
    assert_dtd_valid(xml_string)


SPLIT_SPINE_FCPXML = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE fcpxml>
<fcpxml version="1.14">
    <resources>
        <format id="r1" name="FFVideoFormat1080p24" frameDuration="100/2400s" width="1920" height="1080"/>
        <asset id="r2" name="Picture" start="0s" duration="20s" hasVideo="1" format="r1">
            <media-rep kind="original-media" src="file:///tmp/picture.mov"/>
        </asset>
        <asset id="r3" name="Sound" start="0s" duration="20s" hasAudio="1" audioSources="1" audioChannels="2" audioRate="48000">
            <media-rep kind="original-media" src="file:///tmp/sound.wav"/>
        </asset>
        <effect id="r4" name="Audio Crossfade" uid="FFAudioTransition"/>
    </resources>
    <library>
        <event name="Event">
            <project name="SplitSpine">
                <sequence format="r1" duration="10s" tcStart="0s" tcFormat="NDF" audioLayout="stereo" audioRate="48k">
                    <spine>
                        <asset-clip ref="r2" name="Picture" offset="0s" duration="10s" format="r1">
                            <spine lane="-1" offset="0s">
                                <asset-clip ref="r3" name="A" offset="0s" duration="2s" srcEnable="audio"/>
                                <gap name="Gap" offset="2s" start="0s" duration="3s"/>
                                <asset-clip ref="r3" name="B" offset="5s" duration="2s" srcEnable="audio"/>
                                <transition name="Audio Crossfade" offset="13/2s" duration="1s">
                                    <filter-audio ref="r4" name="Audio Crossfade"/>
                                </transition>
                                <asset-clip ref="r3" name="C" offset="7s" duration="2s" srcEnable="audio"/>
                            </spine>
                        </asset-clip>
                    </spine>
                </sequence>
            </project>
        </event>
    </library>
</fcpxml>
"""


def _lane_spines(xml_string):
    return ET.fromstring(xml_string).findall(".//sequence/spine/*/spine[@lane]")


def _story_starts(track):
    return [
        (type(item).__name__, item.name, round(track.range_of_child(item).start_time.to_seconds(), 3))
        for item in track
    ]


def test_split_spine_rebases_preserved_transition_offsets():
    source = read_from_string(SPLIT_SPINE_FCPXML)
    documents = []
    for _ in range(2):
        xml_string = write_to_string(source)
        picture = _primary_spine(xml_string).find("./clip[@name='Picture']")
        lone = picture.find("./clip[@name='A']")
        assert lone.get("lane") == "-1"
        assert _fcpx_seconds(lone.get("offset")) == 0
        spines = _lane_spines(xml_string)
        assert len(spines) == 1
        segment = spines[0]
        assert _fcpx_seconds(segment.get("offset")) == 5
        assert [(child.tag, child.get("name")) for child in segment] == [
            ("clip", "B"),
            ("transition", "Audio Crossfade"),
            ("clip", "C"),
        ]
        assert _fcpx_seconds(segment.find("./clip[@name='B']").get("offset")) == 0
        assert _fcpx_seconds(segment.find("./transition").get("offset")) == Fraction(3, 2)
        assert _fcpx_seconds(segment.find("./clip[@name='C']").get("offset")) == 2
        assert _negative_primary_offsets(xml_string) == []
        documents.append(xml_string)

        source = read_from_string(xml_string)
        heard = next(
            track
            for track in _first_timeline(source).tracks
            if track.kind == otio.schema.TrackKind.Audio
        )
        starts = _story_starts(heard)
        assert ("Clip", "B", 5.0) in starts
        assert ("Transition", "Audio Crossfade", 6.5) in starts
        assert ("Clip", "C", 7.0) in starts
        assert [name for kind, name, _ in starts if kind == "Clip"] == ["A", "B", "C"]
    first, second = (
        ET.tostring(ET.fromstring(document).find(".//sequence"), encoding="unicode")
        for document in documents
    )
    assert first == second
    assert_dtd_valid(*documents)


def test_compound_stack_marker_is_written_once_across_roundtrips():
    rate = 24
    inner = otio.schema.Track(name="Inner", kind=otio.schema.TrackKind.Video)
    inner.append(_external_clip("Inner", rate=rate, frames=96, url="file:///tmp/inner.mov"))
    compound = otio.schema.Stack(name="Compound", source_range=_range(0, 96, rate))
    compound.append(inner)
    compound.markers.append(_marker("Only", 24, 0, rate))
    obj = _timeline("CompoundMarker", _video_track(compound))

    documents = []
    for _ in range(3):
        xml_string = write_to_string(obj)
        root = ET.fromstring(xml_string)
        markers = root.findall(".//marker")
        assert [marker.get("value") for marker in markers] == ["Only"]
        assert len(root.findall(".//sequence/spine/ref-clip/marker")) == 1
        assert root.find("./resources/media/sequence/spine//marker") is None
        documents.append(xml_string)
        obj = read_from_string(xml_string)
    assert_dtd_valid(*documents)


def test_relative_target_urls_are_kept_relative():
    nested = _external_clip("Nested", url="media/shot.mov")
    parent = _external_clip("Parent", url="../media/parent shot.mov")
    absolute = _external_clip("Absolute", url="/Volumes/Fixture/media/shot.mov")
    xml_string = write_to_string(
        _timeline("Relative", _video_track(nested, parent, absolute))
    )
    sources = [
        element.get("src")
        for element in ET.fromstring(xml_string).findall("./resources/asset/media-rep")
    ]
    assert "media/shot.mov" in sources
    assert "../media/parent shot.mov" in sources
    assert "file:///Volumes/Fixture/media/shot.mov" in sources
    assert not any(source.startswith("file:///media") for source in sources)
    assert not any(source.startswith("file:///..") for source in sources)

    roundtrip = _first_timeline(read_from_string(xml_string))
    urls = {
        clip.name: clip.media_reference.target_url
        for clip in roundtrip.find_clips()
    }
    assert urls["Nested"] == "media/shot.mov"
    assert urls["Parent"] == "../media/parent shot.mov"
    assert_dtd_valid(xml_string)


def _connected_transition_document(picture_start, anchored):
    return """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE fcpxml>
<fcpxml version="1.14">
    <resources>
        <format id="r1" name="FFVideoFormat1080p24" frameDuration="100/2400s" width="1920" height="1080"/>
        <asset id="r2" name="Picture" start="0s" duration="7200s" hasVideo="1" format="r1">
            <media-rep kind="original-media" src="file:///tmp/picture.mov"/>
        </asset>
        <asset id="r3" name="Sound" start="0s" duration="7200s" hasAudio="1" audioSources="1" audioChannels="2" audioRate="48000">
            <media-rep kind="original-media" src="file:///tmp/sound.wav"/>
        </asset>
        <effect id="r4" name="Audio Crossfade" uid="FFAudioTransition"/>
    </resources>
    <library>
        <event name="Event">
            <project name="Abutting">
                <sequence format="r1" duration="10s" tcStart="0s" tcFormat="NDF" audioLayout="stereo" audioRate="48k">
                    <spine>
                        <asset-clip ref="r2" name="Picture" offset="0s" start="{start}" duration="10s" format="r1">
                            {anchored}
                        </asset-clip>
                    </spine>
                </sequence>
            </project>
        </event>
    </library>
</fcpxml>
""".format(start=picture_start, anchored=anchored)


ABUTTING_TRANSITION_CASES = (
    (
        "1f-i",
        "3600s",
        """
        <spine lane="-1" offset="3600s">
            <asset-clip ref="r3" name="A" offset="0s" duration="2s" srcEnable="audio"/>
            <transition name="Audio Crossfade" offset="3/2s" duration="1s">
                <filter-audio ref="r4" name="Audio Crossfade"/>
            </transition>
        </spine>
        <asset-clip ref="r3" name="B" lane="-1" offset="3602s" duration="2s" srcEnable="audio"/>
        """,
    ),
    (
        "1f-ii",
        "0s",
        """
        <spine lane="-1" offset="5s">
            <asset-clip ref="r3" name="A" offset="0s" duration="2s" srcEnable="audio"/>
            <transition name="Audio Crossfade" offset="3/2s" duration="1s">
                <filter-audio ref="r4" name="Audio Crossfade"/>
            </transition>
        </spine>
        <asset-clip ref="r3" name="B" lane="-1" offset="7s" duration="2s" srcEnable="audio"/>
        """,
    ),
    (
        "1f-iii",
        "0s",
        """
        <spine lane="-1" offset="0s">
            <asset-clip ref="r3" name="A" offset="0s" duration="2s" srcEnable="audio"/>
            <transition name="Audio Crossfade" offset="3/2s" duration="1s">
                <filter-audio ref="r4" name="Audio Crossfade"/>
            </transition>
        </spine>
        <spine lane="-1" offset="2s">
            <asset-clip ref="r3" name="B" offset="0s" duration="2s" srcEnable="audio"/>
        </spine>
        """,
    ),
)


@pytest.mark.parametrize(("case_name", "picture_start", "anchored"), ABUTTING_TRANSITION_CASES)
def test_abutting_spine_keeps_transition_offset(case_name, picture_start, anchored):
    del case_name
    source = read_from_string(_connected_transition_document(picture_start, anchored))
    documents = []
    for _ in range(2):
        xml_string = write_to_string(source)
        transitions = ET.fromstring(xml_string).findall(".//transition")
        assert len(transitions) == 1
        assert transitions[0].get("offset") == "3/2s"
        documents.append(xml_string)
        source = read_from_string(xml_string)
    assert_dtd_valid(*documents)
