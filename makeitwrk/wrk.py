# makeitwrk - read Cakewalk WRK files and convert them to Standard MIDI Files
# Copyright (C) 2011-2026 Jeremy Carbaugh
#
# The chunk layouts in this module are derived from the WRK reader in the
# drumstick library (library/file/qwrk.cpp),
# Copyright (C) 2010-2026 Pedro Lopez-Cabanillas <plcl@users.sf.net>,
# which is licensed under the GNU General Public License, version 3 or later.
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.

"""Reader for Cakewalk WRK sequencer files.

A WRK file is the 8-byte magic ``CAKEWALK``, a 0x1A byte, a minor and a major
version byte, and then a sequence of chunks. Each chunk is a one-byte type, a
little-endian 32-bit length and that many bytes of payload. Type 255 ends the
file and has no length. All integers are little-endian.

The chunk layouts follow the WRK reader in the drumstick library
(https://github.com/pedrolcl/drumstick, library/file/qwrk.cpp), which is the
most complete public description of the format.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field

MAGIC = b"CAKEWALK"
END_CHUNK = 255

# Cakewalk was a Windows program; text is in the ANSI code page of the machine
# that wrote the file. cp1252 is the best available guess.
ENCODING = "cp1252"

CHUNK_NAMES = {
    1: "TRACK",
    2: "STREAM",
    3: "VARS",
    4: "TEMPO",
    5: "METER",
    6: "SYSEX",
    7: "MEMRGN",
    8: "COMMENTS",
    9: "TRKOFFS",
    10: "TIMEBASE",
    11: "TIMEFMT",
    12: "TRKREPS",
    14: "TRKPATCH",
    15: "NTEMPO",
    16: "THRU",
    18: "LYRICS",
    19: "TRKVOL",
    20: "SYSEX2",
    21: "MARKERS",
    22: "STRTAB",
    23: "METERKEY",
    24: "TRKNAME",
    26: "VARIABLE",
    27: "NTRKOFS",
    30: "TRKBANK",
    36: "NTRACK",
    44: "NSYSEX",
    45: "NSTREAM",
    49: "SGMNT",
    74: "SOFTVER",
}

_CHANNEL_KINDS = {
    0x90: "note",
    0xA0: "key_pressure",
    0xB0: "control",
    0xC0: "program",
    0xD0: "channel_pressure",
    0xE0: "pitch_bend",
    0xF0: "sysex_bank",
}


class WrkError(ValueError):
    """The data is not a WRK file, or a chunk is malformed."""


@dataclass
class Event:
    """One entry in a track's event stream.

    ``kind`` decides which fields are meaningful:

    ================  =========================================================
    note              channel, data1=key, data2=velocity, duration (ticks)
    key_pressure      channel, data1=key, data2=pressure
    control           channel, data1=controller, data2=value
    program           channel, data1=program
    channel_pressure  channel, data1=pressure
    pitch_bend        channel, data1=LSB, data2=MSB
    sysex_bank        data1=number of the sysex bank to send
    sysex             data=raw message
    text, lyric       data1=text type, text
    expression        data1=code, text          (staff view marking)
    hairpin           data1=code, duration      (staff view marking)
    chord             text=chord name, data=fretboard diagram
    ================  =========================================================
    """

    time: int
    kind: str
    channel: int = 0
    data1: int = 0
    data2: int = 0
    duration: int = 0
    text: str = ""
    data: bytes = b""


@dataclass
class Track:
    number: int
    name: str = ""
    instrument: str = ""  # second name field of the old TRACK chunk
    channel: int | None = None  # forced channel 0-15, None = keep event channels
    bank: int | None = None
    patch: int | None = None
    volume: int | None = None
    pan: int | None = None
    key_offset: int = 0  # "Key+" transposition applied on playback
    velocity_offset: int = 0  # "Vel+" applied on playback
    time_offset: int = 0  # "Time+" in ticks applied on playback
    port: int = 0
    muted: bool = False
    events: list[Event] = field(default_factory=list)

    @property
    def length(self) -> int:
        """Tick at which the last event of the track ends."""
        return max((e.time + e.duration for e in self.events), default=0)


@dataclass
class Tempo:
    time: int  # ticks
    bpm: float


@dataclass
class Meter:
    measure: int  # 1-based
    numerator: int
    denominator: int
    key: int | None = None  # sharps (positive) or flats (negative)


@dataclass
class Marker:
    time: int  # ticks, or SMPTE frames when ``smpte`` is set
    text: str
    smpte: bool = False


@dataclass
class SysexBank:
    number: int
    name: str
    data: bytes
    autosend: bool = False
    port: int = 0


@dataclass
class Chunk:
    type: int
    offset: int  # file offset of the type byte
    data: bytes
    summary: str = ""  # decoded one-liner, empty for chunks we do not understand

    @property
    def name(self) -> str:
        return CHUNK_NAMES.get(self.type, "?")


@dataclass
class Song:
    version: tuple[int, int]  # (major, minor)
    timebase: int = 120  # ticks per quarter note
    tracks: dict[int, Track] = field(default_factory=dict)
    tempos: list[Tempo] = field(default_factory=list)
    meters: list[Meter] = field(default_factory=list)
    markers: list[Marker] = field(default_factory=list)
    sysex_banks: dict[int, SysexBank] = field(default_factory=dict)
    variables: dict[str, bytes] = field(default_factory=dict)
    settings: dict[str, int] = field(default_factory=dict)  # VARS chunk
    comments: str = ""
    software: str = ""
    chunks: list[Chunk] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def track(self, number: int) -> Track:
        """Return track ``number``, creating it on first reference."""
        if number not in self.tracks:
            self.tracks[number] = Track(number)
        return self.tracks[number]

    def text_variable(self, name: str) -> str:
        """A VARIABLE record such as Title, Author or Copyright as text."""
        return decode(self.variables.get(name, b""))

    @property
    def title(self) -> str:
        return self.text_variable("Title")

    @property
    def length(self) -> int:
        return max((t.length for t in self.tracks.values()), default=0)


def decode(raw: bytes) -> str:
    """Decode a fixed-size string field, which ends at the first NUL."""
    return raw.split(b"\0", 1)[0].decode(ENCODING, errors="replace")


class _Reader:
    """Bounds-checked cursor over one chunk's payload."""

    __slots__ = ("data", "pos")

    def __init__(self, data: bytes):
        self.data = data
        self.pos = 0

    @property
    def remaining(self) -> int:
        return len(self.data) - self.pos

    def take(self, n: int) -> bytes:
        if n > self.remaining:
            raise WrkError(f"needs {n} more bytes but only {self.remaining} remain")
        raw = self.data[self.pos : self.pos + n]
        self.pos += n
        return raw

    def skip(self, n: int) -> None:
        self.take(n)

    def rest(self) -> bytes:
        return self.take(self.remaining)

    def u8(self) -> int:
        return self.take(1)[0]

    def s8(self) -> int:
        return struct.unpack("<b", self.take(1))[0]

    def u16(self) -> int:
        return struct.unpack("<H", self.take(2))[0]

    def s16(self) -> int:
        return struct.unpack("<h", self.take(2))[0]

    def u24(self) -> int:
        return int.from_bytes(self.take(3), "little")

    def u32(self) -> int:
        return struct.unpack("<I", self.take(4))[0]

    def s32(self) -> int:
        return struct.unpack("<i", self.take(4))[0]

    def text(self, n: int) -> str:
        return decode(self.take(n))


def _unset(value: int) -> int | None:
    """Track parameters use -1 for "not set"."""
    return value if value >= 0 else None


# --- chunk handlers ---------------------------------------------------------
#
# Each handler stores what it reads on the song as it goes, so that a chunk
# that turns out shorter than expected still contributes its leading fields,
# and returns a one-line description for the chunk dump.


def _timebase(song: Song, r: _Reader) -> str:
    song.timebase = r.u16()
    return f"{song.timebase} ticks per quarter note"


def _vars(song: Song, r: _Reader) -> str:
    s = song.settings
    s["now"], s["from"], s["thru"] = r.u32(), r.u32(), r.u32()
    s["key_signature"] = r.s8()
    s["clock"], s["auto_save"], s["play_delay"] = r.u8(), r.u8(), r.u8()
    r.skip(1)
    for name in ("zero_controllers", "send_spp", "send_continue", "patch_search", "auto_stop"):
        s[name] = r.u8()
    s["stop_time"] = r.u32()
    s["auto_rewind"] = r.u8()
    s["rewind_time"] = r.u32()
    for name in ("metronome_play", "metronome_record", "metronome_accent", "count_in"):
        s[name] = r.u8()
    r.skip(2)
    s["thru_on"] = r.u8()
    r.skip(19)
    s["auto_restart"] = r.u8()
    for name in ("tempo_offset_current", "tempo_offset_1", "tempo_offset_2", "tempo_offset_3"):
        s[name] = r.u8()
    r.skip(2)
    s["punch_enabled"] = r.u8()
    s["punch_in_time"], s["punch_out_time"], s["end_all_time"] = r.u32(), r.u32(), r.u32()
    return f"now={s['now']} from={s['from']} thru={s['thru']}"


def _tempo(scale: float):
    def handler(song: Song, r: _Reader) -> str:
        found = []
        for _ in range(r.u16()):
            time = r.u32()
            r.skip(4)
            bpm = r.u16() * scale
            r.skip(8)
            song.tempos.append(Tempo(time, bpm))
            found.append(f"{bpm:g} bpm at {time}")
        return ", ".join(found)

    return handler


def _meter(song: Song, r: _Reader) -> str:
    found = []
    for _ in range(r.u16()):
        r.skip(4)
        meter = Meter(r.u16(), r.u8(), 1 << r.u8())
        r.skip(4)
        song.meters.append(meter)
        found.append(f"{meter.numerator}/{meter.denominator} at measure {meter.measure}")
    return ", ".join(found)


def _meter_key(song: Song, r: _Reader) -> str:
    found = []
    for _ in range(r.u16()):
        meter = Meter(r.u16(), r.u8(), 1 << r.u8(), r.s8())
        song.meters.append(meter)
        found.append(
            f"{meter.numerator}/{meter.denominator} key {meter.key:+d} at measure {meter.measure}"
        )
    return ", ".join(found)


def _old_track(song: Song, r: _Reader) -> str:
    track = song.track(r.u16())
    track.name = r.text(r.u8())
    track.instrument = r.text(r.u8())
    channel = r.s8()
    track.channel = channel & 0x0F if channel >= 0 else None
    track.key_offset = r.s8()
    track.velocity_offset = r.s8()
    track.port = r.u8()
    track.muted = bool(r.u8() & 2)
    return f"track {track.number} {track.name!r} channel={track.channel}"


def _new_track(song: Song, r: _Reader) -> str:
    track = song.track(r.u16())
    track.name = r.text(r.u8())
    track.bank = _unset(r.s16())
    track.patch = _unset(r.s16())
    track.volume = _unset(r.s16())
    track.pan = _unset(r.s16())
    track.key_offset = r.s8()
    track.velocity_offset = r.s8()
    r.skip(7)
    track.port = r.u8()
    track.channel = _unset(r.s8())
    track.muted = r.u8() != 0
    return (
        f"track {track.number} {track.name!r} channel={track.channel} "
        f"bank={track.bank} patch={track.patch}"
    )


def _track_name(song: Song, r: _Reader) -> str:
    track = song.track(r.u16())
    track.name = r.text(r.u8())
    return f"track {track.number} {track.name!r}"


def _track_field(attr: str, read: str, unset: bool = False):
    def handler(song: Song, r: _Reader) -> str:
        track = song.track(r.u16())
        value = getattr(r, read)()
        setattr(track, attr, _unset(value) if unset else value)
        return f"track {track.number} {attr}={value}"

    return handler


def _events(song: Song, r: _Reader, track: Track, count: int, lyrics: bool = False) -> str:
    """Read ``count`` variable-size events (NSTREAM, SGMNT and LYRICS chunks)."""
    for _ in range(count):
        time, status = r.u24(), r.u8()
        if status >= 0x90:
            kind = status & 0xF0
            event = Event(time, _CHANNEL_KINDS[kind], channel=status & 0x0F, data1=r.u8())
            if kind in (0x90, 0xA0, 0xB0, 0xE0):
                event.data2 = r.u8()
            if kind == 0x90:
                event.duration = r.u16()
        elif status == 5:
            event = Event(time, "expression", data1=r.u16())
            event.text = r.text(r.u32())
        elif status == 6:
            event = Event(time, "hairpin", data1=r.u16(), duration=r.u16())
            r.skip(4)
        elif status == 7:
            event = Event(time, "chord", text=r.text(r.u32()), data=r.take(13))
        elif status == 8:
            event = Event(time, "sysex", data=r.take(r.u16()))
        else:
            event = Event(time, "lyric" if lyrics else "text", data1=status)
            event.text = r.text(r.u32())
        track.events.append(event)
    return f"track {track.number}, {count} events"


def _old_stream(song: Song, r: _Reader) -> str:
    """STREAM chunks hold fixed 8-byte events."""
    track = song.track(r.u16())
    count = r.u16()
    for _ in range(count):
        time, status, data1, data2, duration = r.u24(), r.u8(), r.u8(), r.u8(), r.u16()
        kind = _CHANNEL_KINDS.get(status & 0xF0)
        if kind is None:
            continue
        event = Event(time, kind, channel=status & 0x0F, data1=data1, data2=data2)
        if kind == "note":
            event.duration = duration
        track.events.append(event)
    return f"track {track.number}, {count} events"


def _new_stream(song: Song, r: _Reader) -> str:
    track = song.track(r.u16())
    r.skip(r.u8())  # segment name
    return _events(song, r, track, r.u32())


def _segment(song: Song, r: _Reader) -> str:
    track = song.track(r.u16())
    r.skip(4 + 8)  # offset, unknown
    r.skip(r.u8())  # segment name
    r.skip(20)
    return _events(song, r, track, r.u32())


def _lyrics(song: Song, r: _Reader) -> str:
    track = song.track(r.u16())
    return _events(song, r, track, r.u32(), lyrics=True)


def _add_bank(song: Song, bank: SysexBank) -> str:
    song.sysex_banks[bank.number] = bank
    return f"bank {bank.number} {bank.name!r}, {len(bank.data)} bytes" + (
        ", autosend" if bank.autosend else ""
    )


def _sysex(song: Song, r: _Reader) -> str:
    number, length, autosend = r.u8(), r.u16(), r.u8() != 0
    name = r.text(r.u8())
    return _add_bank(song, SysexBank(number, name, r.take(length), autosend))


def _sysex2(song: Song, r: _Reader) -> str:
    number, length, flags = r.u16(), r.u32(), r.u8()
    name = r.text(r.u8())
    return _add_bank(
        song, SysexBank(number, name, r.take(length), bool(flags & 0x0F), flags >> 4)
    )


def _new_sysex(song: Song, r: _Reader) -> str:
    number, length, port, autosend = r.u16(), r.u32(), r.u16(), r.u8() != 0
    name = r.text(r.u8())
    return _add_bank(song, SysexBank(number, name, r.take(length), autosend, port))


def _markers(song: Song, r: _Reader) -> str:
    count = r.u32()
    for _ in range(count):
        smpte = r.u8() != 0
        r.skip(1)
        time = r.u24()
        r.skip(5)
        song.markers.append(Marker(time, r.text(r.u8()), smpte))
    return f"{count} markers"


def _comments(song: Song, r: _Reader) -> str:
    song.comments = r.text(r.u16())
    return repr(song.comments)


def _variable(song: Song, r: _Reader) -> str:
    name = r.text(32)
    value = r.rest().rstrip(b"\0")
    song.variables[name] = value
    return f"{name} ({len(value)} bytes)"


def _software(song: Song, r: _Reader) -> str:
    song.software = r.text(r.u8())
    return song.software


_HANDLERS = {
    1: _old_track,
    2: _old_stream,
    3: _vars,
    4: _tempo(1.0),  # whole beats per minute
    5: _meter,
    6: _sysex,
    8: _comments,
    9: _track_field("time_offset", "s16"),
    10: _timebase,
    14: _track_field("patch", "s8", unset=True),
    15: _tempo(0.01),  # hundredths of a beat per minute
    18: _lyrics,
    19: _track_field("volume", "s16", unset=True),
    20: _sysex2,
    21: _markers,
    23: _meter_key,
    24: _track_name,
    26: _variable,
    27: _track_field("time_offset", "s32"),
    30: _track_field("bank", "s16", unset=True),
    36: _new_track,
    44: _new_sysex,
    45: _new_stream,
    49: _segment,
    74: _software,
}


def parse(data: bytes) -> Song:
    """Parse the contents of a WRK file.

    Raises WrkError if the data is not a WRK file at all. Damage further in
    (a truncated file, a chunk shorter than its layout) is recorded in
    ``Song.warnings`` and everything readable is kept.
    """
    if data[: len(MAGIC)] != MAGIC or len(data) < len(MAGIC) + 3:
        raise WrkError("not a Cakewalk WRK file")

    song = Song(version=(data[10], data[9]))
    pos = len(MAGIC) + 3
    while True:
        if pos >= len(data):
            song.warnings.append("file ends without an end chunk")
            break
        chunk_type = data[pos]
        if chunk_type == END_CHUNK:
            break
        start = pos + 5
        if start > len(data):
            song.warnings.append(f"truncated chunk header at offset {pos}")
            break
        (length,) = struct.unpack_from("<I", data, pos + 1)
        if start + length > len(data):
            song.warnings.append(
                f"chunk type {chunk_type} at offset {pos} claims {length} bytes "
                f"but only {len(data) - start} remain; stopped reading there"
            )
            break

        chunk = Chunk(chunk_type, pos, data[start : start + length])
        handler = _HANDLERS.get(chunk_type)
        if handler:
            try:
                chunk.summary = handler(song, _Reader(chunk.data))
            except WrkError as exc:
                chunk.summary = f"malformed: {exc}"
                song.warnings.append(f"{chunk.name} chunk at offset {pos} {exc}")
        song.chunks.append(chunk)
        pos = start + length
    return song


def load(path: str) -> Song:
    with open(path, "rb") as f:
        return parse(f.read())
