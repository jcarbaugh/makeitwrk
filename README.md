# makeitwrk

Reads Cakewalk `.wrk` sequencer files and converts them to Standard MIDI Files.

This started in the early 2000s as an attempt to reverse engineer the format by hand from a hex editor, because there was no documentation to be found. The chunk layouts used now follow the WRK reader in the [drumstick](https://github.com/pedrolcl/drumstick) library, which has since documented most of the format.

## Usage

Needs Python 3.14 and [uv](https://docs.astral.sh/uv/). There are no runtime dependencies.

```bash
uv run main.py info example.wrk          # song settings and track list
uv run main.py dump example.wrk          # every chunk in the file
uv run main.py dump -x example.wrk       # same, with full payloads as hex
uv run main.py midi example.wrk          # writes example.mid
uv run main.py midi example.wrk -o out.mid --skip-muted
```

Pass `-` as the file to read from stdin. `python -m makeitwrk` works as well.

```
$ uv run main.py info example.wrk
Title: untitled
Format version: 3.0
Timebase: 120 ticks per quarter note
Tempo: 80 bpm at tick 0
Meter: 4/4 at measure 1, key signature +0
Length: 3840 ticks

  #  Name                      Ch  Bank Patch  Notes  Other
  1  Drums                     10     -     -    144      0
  2  Guitar                     1     -    88     15      0
  3  Bass                       2     -    33     22      0
```

Track numbers and channels are shown 1-based, as Cakewalk shows them. Bank and patch are the raw values from the file.

From Python:

```python
import makeitwrk

song = makeitwrk.load("example.wrk")
for track in song.tracks.values():
    print(track.name, track.channel, len(track.events))
open("example.mid", "wb").write(makeitwrk.to_midi(song))
```

## What the MIDI file contains

The output is a format 1 file. The first track holds the title, copyright, tempo map, time and key signatures, markers and any auto-send sysex banks. Each WRK track that has events becomes one MIDI track.

- A track's channel, bank, patch, volume and pan are track properties in Cakewalk. They are written as bank select, program change and controller messages at the start of the track, and a track with a channel set plays all of its events on that channel.
- Notes are stored with a duration and become note-on/note-off pairs.
- The track's Key+, Vel+ and Time+ playback offsets are applied to the events.
- Controllers, program changes, pitch bend, aftertouch, sysex, text and lyrics are carried over.
- Staff-view notation (expression marks, hairpins, chord diagrams) and markers locked to SMPTE time are left out, and track repetition counts are ignored.

Instruments are whatever patch numbers the file holds. Nothing is guessed from track names.

## File format

All integers are little-endian.

| Bytes | Content |
| --- | --- |
| 8 | `CAKEWALK` |
| 1 | `0x1A` |
| 1 | minor version |
| 1 | major version |
| ... | chunks |

Each chunk is a one-byte type, a 32-bit length, and that many bytes of payload. A type of 255 ends the file and has no length.

| Type | Name | Content |
| --- | --- | --- |
| 1 | TRACK | old track header: names, channel, Key+, Vel+, port, flags |
| 2 | STREAM | old event stream, fixed 8-byte events |
| 3 | VARS | global settings (now/from/thru, metronome, punch, ...) |
| 4 | TEMPO | tempo map, whole bpm |
| 5 | METER | time signatures by measure |
| 6, 20, 44 | SYSEX, SYSEX2, NSYSEX | sysex banks |
| 8 | COMMENTS | file comments |
| 9, 27 | TRKOFFS, NTRKOFS | track time offset |
| 10 | TIMEBASE | ticks per quarter note |
| 11 | TIMEFMT | SMPTE format and offset (not decoded) |
| 12 | TRKREPS | track repetitions (not decoded) |
| 14 | TRKPATCH | track patch |
| 15 | NTEMPO | tempo map, bpm × 100 |
| 16 | THRU | MIDI thru settings (not decoded) |
| 18 | LYRICS | event stream holding lyrics |
| 19 | TRKVOL | track volume |
| 21 | MARKERS | markers |
| 22 | STRTAB | names of text event types (not decoded) |
| 23 | METERKEY | time and key signatures by measure |
| 24 | TRKNAME | track name |
| 26 | VARIABLE | named record: 32-byte name, then data (`Title`, `Author`, window layout, ...) |
| 30 | TRKBANK | track bank |
| 36 | NTRACK | track header: name, bank, patch, volume, pan, Key+, Vel+, port, channel, mute |
| 45 | NSTREAM | event stream, variable-size events |
| 49 | SGMNT | named segment with an event stream |
| 74 | SOFTVER | name of the program that saved the file |

Other types turn up (28, 31, 46, 47, 51 to 62 in `example.wrk`). They are listed by `dump` with their raw bytes and otherwise ignored.

### Events

In NSTREAM, SGMNT and LYRICS chunks each event starts with a 24-bit time in ticks and a status byte, and its size depends on the status:

| Status | Following bytes |
| --- | --- |
| `9n` note | key, velocity, 16-bit duration |
| `An` `Bn` `En` | two data bytes |
| `Cn` `Dn` | one data byte |
| `Fn` | number of the sysex bank to send |
| 5 expression | 16-bit code, 32-bit length, text |
| 6 hairpin | 16-bit code, 16-bit duration, 4 unknown bytes |
| 7 chord | 32-bit length, name, 13 bytes of diagram |
| 8 sysex | 16-bit length, data |
| anything else | text event: 32-bit length, text |

So a note is eight bytes, for example `C0 03 00 90 33 64 E0 01`: tick 960, note-on channel 1, key 51, velocity 100, duration 480.

## How well tested is this

`example.wrk` (format version 3.0) parses cleanly, and the tests check its tempo, meter, track settings, note counts, channels and note lengths in the MIDI output. The other chunk types, including the whole pre-2.0 format, are implemented from drumstick's reader and tested only against files built by the test suite, not against files from a real Cakewalk. A damaged or truncated file produces warnings and keeps whatever could be read.

```bash
uv run pytest
```

## Credits and license

The chunk layouts in `makeitwrk/wrk.py` are derived from the WRK reader in [drumstick](https://github.com/pedrolcl/drumstick) (`library/file/qwrk.cpp`), copyright © 2010-2026 Pedro Lopez-Cabanillas and licensed under the GNU General Public License, version 3 or later. Without that work most of this format would still be a hex dump with question marks on it.

makeitwrk is copyright © 2011-2026 Jeremy Carbaugh and is licensed under the same terms: GPL version 3 or, at your option, any later version. See [LICENSE](LICENSE).
