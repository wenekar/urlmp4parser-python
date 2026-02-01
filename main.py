from dataclasses import dataclass
import requests


@dataclass
class TrackInfo:
    id: int
    type: str  # "Video" or "Audio"
    codec_id: str  # "avc1", "mp4a", etc.
    format: str  # "AVC", "AAC", etc.
    duration: float  # seconds
    # Video specific
    width: int | None = None
    height: int | None = None
    framerate: float | None = None
    frame_count: int | None = None
    stream_size: int | None = None
    bitrate: int | None = None
    # Audio specific
    sample_rate: int | None = None
    channels: int | None = None


CODEC_FORMATS = {
    b"avc1": "AVC",
    b"avc3": "AVC",
    b"hvc1": "HEVC",
    b"hev1": "HEVC",
    b"vp08": "VP8",
    b"vp09": "VP9",
    b"av01": "AV1",
    b"mp4a": "AAC",
    b"ac-3": "AC-3",
    b"ec-3": "E-AC-3",
    b"Opus": "Opus",
}


def find_box(data: bytes, name: bytes) -> bytes | None:
    offset = data.find(name)
    if offset == -1:
        return None
    size = int.from_bytes(data[offset-4:offset], "big")
    return data[offset+4: offset + size - 4]


def find_all(data: bytes, needle: bytes) -> list[int]:
    positions = []
    pos = 0
    while (pos := data.find(needle, pos)) != -1:
        positions.append(pos)
        pos += 1
    return positions


def parse_mvhd(mvhd: bytes) -> tuple[int, int]:
    """Returns (timescale, duration)"""
    version = mvhd[0]
    if version == 1:
        timescale = int.from_bytes(mvhd[20:24], "big")
        duration = int.from_bytes(mvhd[24:32], "big")
    else:
        timescale = int.from_bytes(mvhd[12:16], "big")
        duration = int.from_bytes(mvhd[16:20], "big")
    return timescale, duration


def parse_mdhd(mdhd: bytes) -> tuple[int, int]:
    """Returns (timescale, duration) for this track"""
    version = mdhd[0]
    if version == 1:
        timescale = int.from_bytes(mdhd[20:24], "big")
        duration = int.from_bytes(mdhd[24:32], "big")
    else:
        timescale = int.from_bytes(mdhd[12:16], "big")
        duration = int.from_bytes(mdhd[16:20], "big")
    return timescale, duration


def parse_tkhd(tkhd: bytes) -> tuple[int, int]:
    """Returns (width, height) as integers"""
    version = tkhd[0]
    if version == 1:
        width = int.from_bytes(tkhd[84:88], "big") >> 16
        height = int.from_bytes(tkhd[88:92], "big") >> 16
    else:
        width = int.from_bytes(tkhd[76:80], "big") >> 16
        height = int.from_bytes(tkhd[80:84], "big") >> 16
    return width, height


def parse_mp4a(mp4a: bytes) -> tuple[int, int]:
    """Returns (sample_rate, channels)"""
    version = int.from_bytes(mp4a[8:10], "big")

    if version == 2:
        channels = int.from_bytes(mp4a[40:44], "big")
        sample_rate = int.from_bytes(mp4a[32:40], "big")  # 64-bit float, but usually integer
    else:
        channels = int.from_bytes(mp4a[16:18], "big")
        sample_rate = int.from_bytes(mp4a[24:28], "big") >> 16  # 16.16 fixed point

    return sample_rate, channels


def parse_stts(stts: bytes, timescale: int) -> tuple[int, float]:
    """Returns (frame_count, framerate)"""
    entry_count = int.from_bytes(stts[4:8], "big")
    total_samples = 0
    total_duration = 0

    offset = 8
    for _ in range(entry_count):
        sample_count = int.from_bytes(stts[offset: offset + 4], "big")
        sample_delta = int.from_bytes(stts[offset+4: offset + 8], "big")
        total_samples += sample_count
        total_duration += sample_count * sample_delta
        offset += 8

    if total_duration > 0:
        framerate = (total_samples * timescale) / total_duration
    else:
        framerate = 0

    return total_samples, round(framerate, 3)


def parse_stsz(stsz: bytes) -> tuple[int, int]:
    """Returns (sample_count, total_size)"""
    sample_size = int.from_bytes(stsz[4:8], "big")
    sample_count = int.from_bytes(stsz[8:12], "big")

    if sample_size != 0:
        return sample_count, sample_count * sample_size

    total = 0
    offset = 12
    for _ in range(sample_count):
        total += int.from_bytes(stsz[offset: offset + 4], "big")
        offset += 4

    return sample_count, total


def parse_tracks(moov_data: bytes) -> list[TrackInfo]:
    tracks = []

    # Get movie-level duration
    mvhd = find_box(moov_data, b"mvhd")
    movie_timescale, movie_duration = parse_mvhd(mvhd) if mvhd else (1, 0)

    for i, offset in enumerate(find_all(moov_data, b"trak"), start=1):
        size = int.from_bytes(moov_data[offset-4: offset], "big")
        trak_data = moov_data[offset+4: offset + size - 4]

        hdlr = find_box(trak_data, b"hdlr")
        stsd = find_box(trak_data, b"stsd")
        mdhd = find_box(trak_data, b"mdhd")
        tkhd = find_box(trak_data, b"tkhd")

        if not hdlr or not stsd:
            continue

        track_type = hdlr[8:12]
        codec = stsd[12:16]

        # Duration
        if mdhd:
            timescale, duration_units = parse_mdhd(mdhd)
            duration = duration_units / timescale if timescale else 0
        else:
            duration = movie_duration / movie_timescale if movie_timescale else 0

        track = TrackInfo(
            id=i,
            type="Video"
            if track_type == b"vide"
            else "Audio"
            if track_type == b"soun"
            else track_type.decode(),
            codec_id=codec.decode("ascii", errors="replace"),
            format=CODEC_FORMATS.get(codec, "Unknown"),
            duration=round(duration, 3),
        )

        stts = find_box(trak_data, b"stts")
        stsz = find_box(trak_data, b"stsz")

        if track_type == b"vide" and tkhd:
            track.width, track.height = parse_tkhd(tkhd)
            if stts and mdhd:
                track.frame_count, track.framerate = parse_stts(stts, timescale)
            if stsz:
                _, track.stream_size = parse_stsz(stsz)
                if duration > 0:
                    track.bitrate = int((track.stream_size * 8) / duration)

        if track_type == b"soun" and codec == b"mp4a":
            mp4a = find_box(stsd, b"mp4a")
            if mp4a:
                track.sample_rate, track.channels = parse_mp4a(mp4a)

        tracks.append(track)

    return tracks


def fetch_moov(url: str) -> bytes | None:
    READ_RANGE = 131072

    # Try head
    r = requests.get(url, headers={"Range": f"bytes=0-{READ_RANGE - 1}"})
    file_size = int(r.headers["content-range"].split("/")[-1])
    data = r.content
    base_offset = 0

    moov_pos = data.find(b"moov")

    if moov_pos == -1:
        # Try tail
        base_offset = file_size - READ_RANGE
        r = requests.get(url, headers={"Range": f"bytes={base_offset}-{file_size - 1}"})
        data = r.content
        moov_pos = data.find(b"moov")

        if moov_pos == -1:
            return None

    moov_size = int.from_bytes(data[moov_pos-4:moov_pos], "big")
    moov_abs_start = base_offset + moov_pos - 4

    # Check if we have full moov
    have_until = base_offset + len(data)
    need_until = moov_abs_start + moov_size

    if need_until <= have_until:
        return data[moov_pos+4: moov_pos + moov_size - 4]

    r = requests.get(url, headers={"Range": f"bytes={moov_abs_start}-{need_until - 1}"})
    return r.content


def main(url: str):
    moov_data = fetch_moov(url)
    if not moov_data:
        print("No moov found")
        return

    tracks = parse_tracks(moov_data)
    for t in tracks:
        print(t)


if __name__ == "__main__":
    # This here is an example url:
    main("https://download.blender.org/peach/bigbuckbunny_movies/big_buck_bunny_1080p_h264.mov")
