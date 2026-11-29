# Copyright (C) 2011-2026 Jeremy Carbaugh
# SPDX-License-Identifier: GPL-3.0-or-later

"""Command line interface: inspect WRK files and convert them to MIDI."""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from pathlib import Path

from .midi import exported_tracks, to_midi
from .wrk import Song, WrkError, parse

_TEXT_VARIABLES = ("Title", "Subtitle", "Author", "Copyright", "Instructions", "Keywords")


def _read(path: str) -> bytes:
    if path == "-":
        return sys.stdin.buffer.read()
    return Path(path).read_bytes()


def _shown(value: int | None, offset: int = 0) -> str:
    return "-" if value is None else str(value + offset)


def _info(song: Song) -> None:
    for name in _TEXT_VARIABLES:
        if text := song.text_variable(name):
            print(f"{name}: {text}")
    print(f"Format version: {song.version[0]}.{song.version[1]}")
    if song.software:
        print(f"Saved by: {song.software}")
    print(f"Timebase: {song.timebase} ticks per quarter note")
    for tempo in song.tempos:
        print(f"Tempo: {tempo.bpm:g} bpm at tick {tempo.time}")
    for meter in song.meters:
        key = "" if meter.key is None else f", key signature {meter.key:+d}"
        print(f"Meter: {meter.numerator}/{meter.denominator} at measure {meter.measure}{key}")
    print(f"Length: {song.length} ticks")
    for marker in song.markers:
        print(f"Marker: {marker.text!r} at {marker.time}")
    if song.comments:
        print(f"Comments: {song.comments}")

    print()
    print(f"{'#':>3}  {'Name':<24} {'Ch':>3} {'Bank':>5} {'Patch':>5} {'Notes':>6} {'Other':>6}")
    for number, track in sorted(song.tracks.items()):
        kinds = Counter(event.kind for event in track.events)
        notes = kinds.pop("note", 0)
        name = track.name + (" (muted)" if track.muted else "")
        print(
            f"{number + 1:>3}  {name:<24} {_shown(track.channel, 1):>3} "
            f"{_shown(track.bank):>5} {_shown(track.patch):>5} "
            f"{notes:>6} {sum(kinds.values()):>6}"
        )


def _dump(song: Song, full_hex: bool) -> None:
    print("offset  type name      length  contents")
    for chunk in song.chunks:
        if chunk.summary and not full_hex:
            contents = chunk.summary
        elif full_hex or len(chunk.data) <= 24:
            contents = chunk.data.hex(" ")
        else:
            contents = chunk.data[:24].hex(" ") + " ..."
        print(f"{chunk.offset:06x}  {chunk.type:>4} {chunk.name:<9} {len(chunk.data):>6}  {contents}")


def _convert(song: Song, source: str, output: str | None, skip_muted: bool) -> int:
    if output is None:
        if source == "-":
            print("error: -o is required when reading from stdin", file=sys.stderr)
            return 2
        output = str(Path(source).with_suffix(".mid"))
    tracks = exported_tracks(song, skip_muted)
    if not tracks:
        print("error: no tracks with events to convert", file=sys.stderr)
        return 1
    Path(output).write_bytes(to_midi(song, skip_muted))
    notes = sum(1 for track in tracks for event in track.events if event.kind == "note")
    print(f"Wrote {output}: {len(tracks)} tracks, {notes} notes")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="makeitwrk", description="Inspect Cakewalk WRK files and convert them to MIDI."
    )
    commands = parser.add_subparsers(dest="command", required=True)

    info = commands.add_parser("info", help="show song settings and a track list")
    dump = commands.add_parser("dump", help="list every chunk in the file")
    dump.add_argument("-x", "--hex", action="store_true", help="show full payloads as hex")
    midi = commands.add_parser("midi", help="convert to a Standard MIDI File")
    midi.add_argument("-o", "--output", help="output path (default: input name with .mid)")
    midi.add_argument("--skip-muted", action="store_true", help="leave out muted tracks")
    for command in (info, dump, midi):
        command.add_argument("file", help="WRK file, or - for stdin")

    args = parser.parse_args(argv)
    try:
        song = parse(_read(args.file))
    except (OSError, WrkError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    for warning in song.warnings:
        print(f"warning: {warning}", file=sys.stderr)

    if args.command == "info":
        _info(song)
    elif args.command == "dump":
        _dump(song, args.hex)
    else:
        return _convert(song, args.file, args.output, args.skip_muted)
    return 0
