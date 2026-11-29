import struct
from pathlib import Path

import pytest

from makeitwrk import WrkError, parse, to_midi
from makeitwrk.cli import main

EXAMPLE = Path(__file__).parent.parent / "example.wrk"


def wrk(*chunks: tuple[int, bytes], end: bool = True) -> bytes:
    """Build a WRK file from (type, payload) pairs."""
    out = b"CAKEWALK\x1a\x00\x02"
    for kind, payload in chunks:
        out += bytes([kind]) + struct.pack("<I", len(payload)) + payload
    return out + (b"\xff" if end else b"")


def read_midi(data: bytes) -> tuple[int, list[list[tuple[int, bytes]]]]:
    """Minimal SMF reader: returns the division and (tick, message) per track."""
    assert data[:4] == b"MThd"
    _, count, division = struct.unpack(">HHH", data[8:14])
    tracks, pos = [], 14
    for _ in range(count):
        assert data[pos : pos + 4] == b"MTrk"
        end = pos + 8 + struct.unpack(">I", data[pos + 4 : pos + 8])[0]
        pos += 8
        tick, events = 0, []

        def vlq() -> int:
            nonlocal pos
            value = 0
            while True:
                byte = data[pos]
                pos += 1
                value = (value << 7) | (byte & 0x7F)
                if not byte & 0x80:
                    return value

        while pos < end:
            tick += vlq()
            start, status = pos, data[pos]
            pos += 1
            if status == 0xFF:
                pos += 1
                length = vlq()
                pos += length
            elif status in (0xF0, 0xF7):
                length = vlq()
                pos += length
            else:
                pos += 1 if status & 0xF0 in (0xC0, 0xD0) else 2
            events.append((tick, data[start:pos]))
        assert pos == end
        assert events[-1][1] == b"\xff\x2f\x00"
        tracks.append(events)
    return division, tracks


# --- the real file ----------------------------------------------------------


@pytest.fixture(scope="module")
def example():
    return parse(EXAMPLE.read_bytes())


def test_example_song_settings(example):
    assert example.warnings == []
    assert example.version == (3, 0)
    assert example.timebase == 120
    assert example.title == "untitled"
    assert [(t.time, t.bpm) for t in example.tempos] == [(0, 80.0)]
    assert [(m.measure, m.numerator, m.denominator, m.key) for m in example.meters] == [
        (1, 4, 4, 0)
    ]
    assert example.length == 8 * 480


def test_example_tracks(example):
    tracks = [example.tracks[n] for n in sorted(example.tracks)]
    assert [t.name for t in tracks] == ["Drums", "Guitar", "Bass"]
    assert [t.channel for t in tracks] == [9, 0, 1]
    assert [t.patch for t in tracks] == [None, 88, 33]
    assert [t.bank for t in tracks] == [None, None, None]
    assert [len(t.events) for t in tracks] == [144, 15, 22]


def test_example_note_fields_are_full_width(example):
    # Times are 24-bit and durations 16-bit: the guitar holds whole-bar chords
    # (480 ticks), which does not fit in one byte.
    guitar = example.tracks[1].events
    assert {e.duration for e in guitar} == {480}
    assert guitar[0].time == 960
    assert (guitar[0].data1, guitar[0].data2) == (0x33, 100)


def test_example_midi(example):
    division, tracks = read_midi(to_midi(example))
    assert division == 120
    assert len(tracks) == 4
    conductor = [message for _, message in tracks[0]]
    assert b"\xff\x51\x03" + (750_000).to_bytes(3, "big") in conductor  # 80 bpm
    assert b"\xff\x58\x04\x04\x02\x18\x08" in conductor

    for events, channel, notes in zip(tracks[1:], (9, 0, 1), (144, 15, 22)):
        voice = [m for _, m in events if m[0] < 0xF0]
        assert {m[0] & 0x0F for m in voice} == {channel}
        assert sum(m[0] & 0xF0 == 0x90 for m in voice) == notes
        assert sum(m[0] & 0xF0 == 0x80 for m in voice) == notes
    assert (0, bytes([0xC0, 88])) in tracks[2]
    assert (0, bytes([0xC1, 33])) in tracks[3]
    assert max(tick for tick, _ in tracks[2]) == 5 * 480 + 960


# --- chunk layouts the example file does not contain ------------------------


def new_track(number, name, bank=-1, patch=-1, volume=-1, pan=-1, key=0, vel=0, channel=-1, muted=0):
    return (
        struct.pack("<HB", number, len(name))
        + name
        + struct.pack("<hhhhbb7xBbB", bank, patch, volume, pan, key, vel, 0, channel, muted)
    )


def new_stream(number, events):
    return struct.pack("<HBI", number, 0, len(events)) + b"".join(events)


def note(time, key, velocity=100, duration=60, channel=0):
    return time.to_bytes(3, "little") + bytes([0x90 | channel, key, velocity]) + struct.pack(
        "<H", duration
    )


def test_rejects_other_files():
    with pytest.raises(WrkError):
        parse(b"MThd\x00\x00\x00\x06")


def test_old_format_chunks():
    track = struct.pack("<HB", 0, 4) + b"Lead" + bytes([0]) + bytes([2, 0xFE, 5, 0, 2])
    stream = struct.pack("<HH", 0, 2) + note(0, 60, duration=30) + (
        (30).to_bytes(3, "little") + bytes([0xB0, 7, 99, 0, 0])
    )
    tempo = struct.pack("<HI4xH8x", 1, 0, 96)
    meter = struct.pack("<H4xHBB4x", 1, 1, 6, 3)
    song = parse(wrk((10, struct.pack("<H", 96)), (1, track), (2, stream), (4, tempo), (5, meter),
                     (14, struct.pack("<Hb", 0, 12)), (19, struct.pack("<Hh", 0, 100))))
    lead = song.tracks[0]
    assert (lead.name, lead.channel, lead.key_offset, lead.velocity_offset) == ("Lead", 2, -2, 5)
    assert (lead.patch, lead.volume, lead.muted) == (12, 100, True)
    assert [(e.kind, e.time, e.data1, e.data2, e.duration) for e in lead.events] == [
        ("note", 0, 60, 100, 30),
        ("control", 30, 7, 99, 0),
    ]
    assert song.tempos[0].bpm == 96.0
    assert (song.meters[0].numerator, song.meters[0].denominator) == (6, 8)

    _, tracks = read_midi(to_midi(song))
    # Track channel, Key+ and Vel+ are applied to the notes.
    assert (0, bytes([0x92, 58, 105])) in tracks[1]
    assert (30, bytes([0x82, 58, 0])) in tracks[1]
    assert (0, bytes([0xC2, 12])) in tracks[1]
    assert to_midi(song, skip_muted=True).count(b"MTrk") == 1


def test_variable_size_events_and_lyrics():
    text = (10).to_bytes(3, "little") + bytes([1]) + struct.pack("<I", 5) + b"hello"
    bend = (20).to_bytes(3, "little") + bytes([0xE3, 0x01, 0x40])
    program = (20).to_bytes(3, "little") + bytes([0xC3, 7])
    inline = (25).to_bytes(3, "little") + bytes([8]) + struct.pack("<H", 3) + b"\xf0\x7e\xf7"
    lyric = (40).to_bytes(3, "little") + bytes([1]) + struct.pack("<I", 2) + b"la"
    song = parse(wrk(
        (45, new_stream(0, [text, bend, program, inline, note(30, 64)])),
        (18, struct.pack("<HI", 0, 1) + lyric),
    ))
    assert song.warnings == []
    assert [e.kind for e in song.tracks[0].events] == [
        "text", "pitch_bend", "program", "sysex", "note", "lyric",
    ]
    _, tracks = read_midi(to_midi(song))
    messages = [m for _, m in tracks[1]]
    assert b"\xff\x01\x05hello" in messages
    assert b"\xff\x05\x02la" in messages
    assert bytes([0xE3, 0x01, 0x40]) in messages
    assert b"\xf0\x02\x7e\xf7" in messages


def test_markers_sysex_banks_and_meter_positions():
    marker = bytes([0, 0]) + (480).to_bytes(3, "little") + bytes(5) + bytes([5]) + b"Verse"
    bank = struct.pack("<HIHBB", 3, 4, 0, 1, 2) + b"GM" + b"\xf0\x7e\x09\xf7"
    meters = struct.pack("<H", 2) + struct.pack("<HBBb", 1, 3, 2, -1) + struct.pack("<HBBb", 3, 4, 2, 2)
    song = parse(wrk(
        (21, struct.pack("<I", 1) + marker), (44, bank), (23, meters),
        (36, new_track(0, b"Keys", bank=130, volume=90, pan=64, channel=4)),
        (45, new_stream(0, [note(0, 60), note(60, 60, duration=0)])),
    ))
    assert song.markers[0].text == "Verse"
    assert song.sysex_banks[3].autosend

    _, tracks = read_midi(to_midi(song))
    assert (480, b"\xff\x06\x05Verse") in tracks[0]
    assert (0, b"\xf0\x03\x7e\x09\xf7") in tracks[0]
    # Two bars of 3/4 at 120 ticks per quarter put measure 3 at tick 720.
    assert (720, b"\xff\x58\x04\x04\x02\x18\x08") in tracks[0]
    assert (0, b"\xff\x59\x02\xff\x00") in tracks[0]
    assert (720, b"\xff\x59\x02\x02\x00") in tracks[0]

    keys = tracks[1]
    assert [m for _, m in keys[1:5]] == [
        bytes([0xB4, 0, 1]), bytes([0xB4, 32, 2]), bytes([0xB4, 7, 90]), bytes([0xB4, 10, 64]),
    ]
    # A repeated note is released before it is struck again, and a zero-length
    # note still gets its note-on first.
    assert [m[0] for t, m in keys if t == 60 and m[0] != 0xFF] == [0x84, 0x94, 0x84]


def test_damaged_files_keep_what_is_readable():
    good = (45, new_stream(0, [note(0, 60)]))
    short = (45, new_stream(1, [note(0, 62)])[:-3])
    song = parse(wrk(good, short))
    assert len(song.tracks[0].events) == 1
    assert len(song.warnings) == 1 and "NSTREAM" in song.warnings[0]

    truncated = wrk(good, (45, new_stream(1, [note(0, 62)])))[:-6]
    song = parse(truncated)
    assert len(song.tracks[0].events) == 1
    assert "stopped reading" in song.warnings[0]

    assert "end chunk" in parse(wrk(good, end=False)).warnings[0]


def test_cli(tmp_path, capsys):
    out = tmp_path / "song.mid"
    assert main(["midi", str(EXAMPLE), "-o", str(out)]) == 0
    assert out.read_bytes() == to_midi(parse(EXAMPLE.read_bytes()))
    assert main(["info", str(EXAMPLE)]) == 0
    assert main(["dump", str(EXAMPLE)]) == 0
    printed = capsys.readouterr().out
    assert "Tempo: 80 bpm" in printed and "NSTREAM" in printed
    assert main(["info", str(out)]) == 1
