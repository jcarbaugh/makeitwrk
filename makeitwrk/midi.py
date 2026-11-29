# Copyright (C) 2011-2026 Jeremy Carbaugh
# SPDX-License-Identifier: GPL-3.0-or-later

"""Write a parsed WRK song as a Standard MIDI File (format 1)."""

from __future__ import annotations

import struct

from .wrk import ENCODING, Song, Track

# Sort order for events on the same tick: note-offs first so a repeated note is
# released before it is struck again, and a zero-length note's off goes last so
# it still follows its own note-on.
_OFF, _SETUP, _OTHER, _ON, _OFF_ZERO = range(5)

_META_TEXT = 0x01
_META_COPYRIGHT = 0x02
_META_TRACK_NAME = 0x03
_META_LYRIC = 0x05
_META_MARKER = 0x06


def _vlq(value: int) -> bytes:
    """Encode a MIDI variable-length quantity."""
    out = [value & 0x7F]
    value >>= 7
    while value:
        out.append((value & 0x7F) | 0x80)
        value >>= 7
    return bytes(reversed(out))


def _meta(kind: int, payload: bytes) -> bytes:
    return bytes([0xFF, kind]) + _vlq(len(payload)) + payload


def _text(kind: int, text: str) -> bytes:
    return _meta(kind, text.encode(ENCODING, errors="replace"))


def _sysex(data: bytes) -> bytes:
    # A complete message goes out as F0 <length> <rest>. Anything else uses the
    # F7 "escape" form, which sends the bytes exactly as they are.
    if data[:1] == b"\xf0":
        return b"\xf0" + _vlq(len(data) - 1) + data[1:]
    return b"\xf7" + _vlq(len(data)) + data


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


def _chunk(events: list[tuple[int, int, bytes]]) -> bytes:
    """Serialise (tick, order, message) tuples as an MTrk chunk."""
    body = bytearray()
    now = 0
    # sorted() is stable, so events on one tick with one order keep file order.
    for tick, _, message in sorted(events, key=lambda e: e[:2]):
        body += _vlq(tick - now) + message
        now = tick
    body += b"\x00\xff\x2f\x00"
    return b"MTrk" + struct.pack(">I", len(body)) + bytes(body)


def _conductor(song: Song) -> list[tuple[int, int, bytes]]:
    events = []
    if song.title:
        events.append((0, _SETUP, _text(_META_TRACK_NAME, song.title)))
    if copyright := song.text_variable("Copyright"):
        events.append((0, _SETUP, _text(_META_COPYRIGHT, copyright)))

    for tempo in song.tempos:
        if tempo.bpm > 0:
            usec = _clamp(round(60_000_000 / tempo.bpm), 1, 0xFFFFFF)
            events.append((tempo.time, _OTHER, _meta(0x51, usec.to_bytes(3, "big"))))

    # Meter changes are stored by measure number, so walk the bars to find the
    # tick each one falls on.
    tick, measure, bar, key = 0, 1, song.timebase * 4, None
    for meter in sorted(song.meters, key=lambda m: m.measure):
        tick += max(0, meter.measure - measure) * bar
        measure = max(measure, meter.measure)
        bar = song.timebase * 4 * meter.numerator // meter.denominator
        power = meter.denominator.bit_length() - 1
        events.append((tick, _OTHER, _meta(0x58, bytes([meter.numerator, power, 24, 8]))))
        if meter.key is not None and meter.key != key:
            key = meter.key
            sharps = _clamp(key, -7, 7)
            events.append((tick, _OTHER, _meta(0x59, bytes([sharps & 0xFF, 0]))))

    for marker in song.markers:
        if not marker.smpte:  # SMPTE-locked markers have no tick position
            events.append((marker.time, _OTHER, _text(_META_MARKER, marker.text)))
    return events


def _track(song: Song, track: Track) -> list[tuple[int, int, bytes]]:
    events = [(0, _SETUP, _text(_META_TRACK_NAME, track.name or f"Track {track.number + 1}"))]

    # Bank, patch, volume and pan are track properties in Cakewalk; in a MIDI
    # file they become messages at the start of the track.
    channel = track.channel
    if channel is None:
        channel = next((e.channel for e in track.events if e.kind in _CHANNEL_STATUS), 0)

    def control(number: int, value: int) -> None:
        events.append((0, _SETUP, bytes([0xB0 | channel, number, value & 0x7F])))

    if track.bank is not None:
        control(0, track.bank >> 7)
        control(32, track.bank)
    if track.patch is not None:
        events.append((0, _SETUP, bytes([0xC0 | channel, track.patch & 0x7F])))
    if track.volume is not None:
        control(7, _clamp(track.volume, 0, 127))
    if track.pan is not None:
        control(10, _clamp(track.pan, 0, 127))

    for event in track.events:
        tick = max(0, event.time + track.time_offset)
        # A track with a channel set plays everything on that channel.
        ch = event.channel if track.channel is None else track.channel

        if event.kind == "note":
            key = _clamp(event.data1 + track.key_offset, 0, 127)
            velocity = _clamp(event.data2 + track.velocity_offset, 1, 127)
            off = _OFF if event.duration else _OFF_ZERO
            events.append((tick, _ON, bytes([0x90 | ch, key, velocity])))
            events.append((tick + event.duration, off, bytes([0x80 | ch, key, 0])))
        elif event.kind == "key_pressure":
            key = _clamp(event.data1 + track.key_offset, 0, 127)
            events.append((tick, _OTHER, bytes([0xA0 | ch, key, event.data2 & 0x7F])))
        elif event.kind in ("control", "pitch_bend"):
            status = _CHANNEL_STATUS[event.kind] | ch
            events.append((tick, _OTHER, bytes([status, event.data1 & 0x7F, event.data2 & 0x7F])))
        elif event.kind in ("program", "channel_pressure"):
            status = _CHANNEL_STATUS[event.kind] | ch
            events.append((tick, _OTHER, bytes([status, event.data1 & 0x7F])))
        elif event.kind == "sysex":
            if event.data:
                events.append((tick, _OTHER, _sysex(event.data)))
        elif event.kind == "sysex_bank":
            bank = song.sysex_banks.get(event.data1)
            if bank and bank.data:
                events.append((tick, _OTHER, _sysex(bank.data)))
        elif event.kind == "lyric":
            events.append((tick, _OTHER, _text(_META_LYRIC, event.text)))
        elif event.kind == "text":
            events.append((tick, _OTHER, _text(_META_TEXT, event.text)))
        # expression, hairpin and chord events are staff-view notation with no
        # MIDI equivalent.
    return events


_CHANNEL_STATUS = {
    "note": 0x90,
    "key_pressure": 0xA0,
    "control": 0xB0,
    "program": 0xC0,
    "channel_pressure": 0xD0,
    "pitch_bend": 0xE0,
}


def exported_tracks(song: Song, skip_muted: bool = False) -> list[Track]:
    """The tracks that end up in the MIDI file: those with events, in order."""
    return [
        track
        for _, track in sorted(song.tracks.items())
        if track.events and not (skip_muted and track.muted)
    ]


def to_midi(song: Song, skip_muted: bool = False) -> bytes:
    """Render the song as the bytes of a format 1 Standard MIDI File."""
    conductor = _conductor(song)
    for bank in song.sysex_banks.values():
        if bank.autosend and bank.data:
            conductor.append((0, _SETUP, _sysex(bank.data)))

    chunks = [_chunk(conductor)]
    chunks += [_chunk(_track(song, track)) for track in exported_tracks(song, skip_muted)]
    header = b"MThd" + struct.pack(">IHHH", 6, 1, len(chunks), song.timebase & 0x7FFF)
    return header + b"".join(chunks)
