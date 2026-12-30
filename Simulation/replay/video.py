"""H.264 preview export; keeps original PNGs as the dataset image source."""
from fractions import Fraction
import hashlib
import json
import math
import re
from pathlib import Path
import subprocess


class VideoError(Exception):
    def __init__(self, code, location, message):
        self.detail = dict(code=code, location=str(location), message=message)
        super().__init__(message)


def run_tool(arguments, location, timeout=90, include_stderr=False):
    try:
        process = subprocess.run([str(arg) for arg in arguments], capture_output=True, timeout=timeout,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as error:
        raise VideoError("video_tool_failed", arguments[0], str(error)) from error
    if process.returncode:
        raise VideoError("video_tool_failed", location, process.stderr.decode("utf-8", errors="replace")[-2400:])
    return (process.stdout, process.stderr) if include_stderr else process.stdout


def encode(output, frames, ffmpeg, fps=None):
    output, ffmpeg = Path(output), Path(ffmpeg)
    if not ffmpeg.is_file():
        raise VideoError("video_tool_missing", ffmpeg, "Run Setup-VideoEncoder.ps1 or supply FFmpeg")
    if not frames:
        raise VideoError("video_empty", output, "No successful frames to encode")
    times = [frame["timestamp_s"] for frame in frames]
    if fps is None:
        rate = Fraction(1, 1) / Fraction(str(times[1]-times[0])).limit_denominator(1000000) if len(times) > 1 else Fraction(30, 1)
    else:
        if not isinstance(fps, (int,float)) or isinstance(fps,bool) or not math.isfinite(fps) or fps <= 0:
            raise VideoError("invalid_video_fps", output, "Expected finite positive FPS")
        rate = Fraction(str(fps)).limit_denominator(1000000)
    if not 0 < rate <= 240 or any(abs((time-times[0])-index/float(rate)) > 1e-8 for index,time in enumerate(times)):
        raise VideoError("unsupported_video_timing", output, "Preview requires uniform samples at 0<FPS<=240")
    rate_text = f"{rate.numerator}/{rate.denominator}"
    listing = ["ffconcat version 1.0"]
    for frame in frames:
        relative = Path(frame["rgb"])
        source = (output / relative).resolve()
        if relative.is_absolute() or not source.is_relative_to(output.resolve()) or not source.is_file():
            raise VideoError("invalid_video_frame", source, "RGB must be inside the run directory")
        name = relative.as_posix().replace("'", "'\\''")
        listing.extend([f"file '{name}'", f"option framerate {rate_text}", f"duration {float(1/rate):.12f}"])
    input_path = output / "video-input.ffconcat"
    input_path.write_text("\n".join(listing)+"\n", encoding="utf-8")
    destination = output / "preview.mp4"
    temporary = output / "preview.pending.mp4"
    if destination.exists() or temporary.exists():
        raise VideoError("video_output_exists", destination, "Existing video is never overwritten")
    # Media Foundation's software H.264 path is supplied by Windows.
    arguments = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-n", "-f", "concat", "-safe", "0",
                 "-i", input_path, "-an", "-c:v", "h264_mf", "-hw_encoding", "0", "-b:v", "4M",
                 "-pix_fmt", "nv12", "-r", rate_text, "-fps_mode", "cfr", "-frames:v", str(len(frames)),
                 "-movflags", "+faststart", temporary]
    run_tool(arguments, temporary)
    decoded, decode_log = run_tool([ffmpeg,"-hide_banner","-nostdin","-xerror","-err_detect","explode",
                                   "-i",temporary,"-map","0:v:0","-an","-fps_mode","passthrough",
                                   "-f","framehash","-hash","sha256","-"], temporary, include_stderr=True)
    try:
        text = decoded.decode("utf-8")
        if not re.search(r"Stream #0:0.*Video: h264\b",decode_log.decode("utf-8",errors="replace")):
            raise ValueError("Encoded input is not identified as H.264")
        timebase = Fraction(re.search(r"^#tb 0: (\d+/\d+)$",text,re.MULTILINE).group(1))
        dimensions = tuple(map(int,re.search(r"^#dimensions 0: (\d+)x(\d+)$",text,re.MULTILINE).groups()))
        rows = [[field.strip() for field in line.split(',')] for line in text.splitlines() if line and not line.startswith('#')]
        timestamps = [float(int(row[2])*timebase) for row in rows]
        if len(timestamps) != len(frames):
            raise ValueError("H.264 or decoded frame count mismatch")
        if any(abs(value-index/float(rate)) > 1e-5 for index,value in enumerate(timestamps)) or any(abs(float(int(row[3])*timebase)-1/float(rate))>1e-5 for row in rows):
            raise ValueError("Decoded video timing mismatch")
        expected_dimensions = json.loads((output / frames[0]["manifest"]).read_text(encoding="utf-8-sig"))
        if dimensions != (expected_dimensions["width"],expected_dimensions["height"]):
            raise ValueError("Decoded video dimensions mismatch")
    except (ValueError, KeyError, IndexError, TypeError, AttributeError) as error:
        raise VideoError("invalid_encoded_video", temporary, str(error)) from error
    temporary.replace(destination)
    (output / "video-framehash.txt").write_bytes(decoded)
    (output / "video-decode.log").write_bytes(decode_log)
    return dict(file="preview.mp4", codec="h264", encoder="h264_mf", hardware_encoding=False,
                fps=rate_text, frame_count=len(frames), duration_s=len(frames)/float(rate),
                source_start_timestamp_s=times[0], decoded_timestamps_s=timestamps,
                sha256=hashlib.sha256(destination.read_bytes()).hexdigest(),
                ffmpeg_sha256=hashlib.sha256(ffmpeg.read_bytes()).hexdigest(),
                decoded_frame_sha256=[row[5] for row in rows], decoded_dimensions=list(dimensions),
                ffmpeg_version=run_tool([ffmpeg,"-version"],ffmpeg).decode("utf-8",errors="replace").splitlines()[0])
