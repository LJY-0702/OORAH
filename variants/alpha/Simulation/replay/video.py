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


class VideoStream:
    """Feed rendered PNG frames to FFmpeg while the persistent scene is running."""

    def __init__(self, output, ffmpeg, fps, width, height, expected_frames):
        self.output, self.ffmpeg = Path(output), Path(ffmpeg)
        self.rate = Fraction(str(fps)).limit_denominator(1000000)
        self.width, self.height, self.expected_frames = width, height, expected_frames
        if not self.ffmpeg.is_file():
            raise VideoError("video_tool_missing", self.ffmpeg, "Run Setup-VideoEncoder.ps1 first")
        if not 0 < self.rate <= 240 or width <= 0 or height <= 0 or expected_frames <= 0:
            raise VideoError("invalid_video_stream", self.output, "Expected positive dimensions, frame count, and 0<FPS<=240")
        self.rate_text = f"{self.rate.numerator}/{self.rate.denominator}"
        self.destination = self.output / "preview.mp4"
        self.temporary = self.output / "preview.pending.mp4"
        self.log_path = self.output / "video-stream-ffmpeg.log"
        if self.destination.exists() or self.temporary.exists():
            raise VideoError("video_output_exists", self.destination, "Existing video is never overwritten")
        arguments = [self.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-f", "rawvideo",
                     "-pix_fmt", "rgb24", "-video_size", f"{width}x{height}", "-framerate", self.rate_text,
                     "-i", "pipe:0", "-an", "-c:v", "h264_mf", "-hw_encoding", "0", "-b:v", "4M",
                     "-pix_fmt", "nv12", "-r", self.rate_text, "-fps_mode", "cfr", "-frames:v",
                     str(expected_frames), "-movflags", "+faststart", self.temporary]
        self._log = self.log_path.open("wb")
        try:
            self._process = subprocess.Popen([str(arg) for arg in arguments], stdin=subprocess.PIPE,
                                             stdout=subprocess.DEVNULL, stderr=self._log,
                                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as error:
            self._log.close()
            raise VideoError("video_tool_failed", self.ffmpeg, str(error)) from error
        self.frame_count = 0

    def write_png(self, path):
        try:
            from PIL import Image
            with Image.open(path) as source:
                image = source.convert("RGB")
                if image.size != (self.width, self.height):
                    raise ValueError(f"Expected {self.width}x{self.height}, got {image.size[0]}x{image.size[1]}")
                data = image.tobytes()
            if self._process.poll() is not None:
                raise ValueError("FFmpeg exited before all frames were streamed")
            self._process.stdin.write(data)
            self._process.stdin.flush()
            self.frame_count += 1
        except (OSError, ValueError, BrokenPipeError) as error:
            raise VideoError("video_stream_failed", path, str(error)) from error

    def abort(self):
        if getattr(self, "_process", None) and self._process.poll() is None:
            try:
                self._process.stdin.close()
                self._process.wait(timeout=3)
            except (OSError, subprocess.TimeoutExpired):
                self._process.kill()
                self._process.wait()
        if getattr(self, "_log", None) and not self._log.closed:
            self._log.close()

    def finish(self):
        try:
            if self._process.stdin and not self._process.stdin.closed:
                self._process.stdin.close()
            exit_code = self._process.wait(timeout=300)
        except (OSError, subprocess.TimeoutExpired) as error:
            self._process.kill()
            self._process.wait()
            self._log.close()
            raise VideoError("video_tool_failed", self.temporary, str(error)) from error
        self._log.close()
        if exit_code:
            detail = self.log_path.read_text(encoding="utf-8", errors="replace")[-2400:]
            raise VideoError("video_tool_failed", self.temporary, detail or f"FFmpeg exit code {exit_code}")
        if self.frame_count != self.expected_frames:
            raise VideoError("video_frame_count", self.temporary,
                             f"Streamed {self.frame_count} frames; expected {self.expected_frames}")
        decoded, decode_log = run_tool([self.ffmpeg, "-hide_banner", "-nostdin", "-xerror", "-err_detect", "explode",
                                        "-i", self.temporary, "-map", "0:v:0", "-an", "-fps_mode", "passthrough",
                                        "-f", "framehash", "-hash", "sha256", "-"], self.temporary,
                                       timeout=300, include_stderr=True)
        try:
            text = decoded.decode("utf-8")
            if not re.search(r"Stream #0:0.*Video: h264\b", decode_log.decode("utf-8", errors="replace")):
                raise ValueError("Encoded input is not identified as H.264")
            timebase = Fraction(re.search(r"^#tb 0: (\d+/\d+)$", text, re.MULTILINE).group(1))
            dimensions = tuple(map(int, re.search(r"^#dimensions 0: (\d+)x(\d+)$", text, re.MULTILINE).groups()))
            rows = [[field.strip() for field in line.split(",")] for line in text.splitlines() if line and not line.startswith("#")]
            timestamps = [float(int(row[2]) * timebase) for row in rows]
            if len(timestamps) != self.expected_frames or dimensions != (self.width, self.height):
                raise ValueError("Decoded video dimensions or frame count mismatch")
            if any(abs(value - index / float(self.rate)) > 1e-5 for index, value in enumerate(timestamps)):
                raise ValueError("Decoded video timing mismatch")
            if any(abs(float(int(row[3]) * timebase) - 1 / float(self.rate)) > 1e-5 for row in rows):
                raise ValueError("Decoded video frame duration mismatch")
        except (ValueError, KeyError, IndexError, TypeError, AttributeError) as error:
            raise VideoError("invalid_encoded_video", self.temporary, str(error)) from error
        self.temporary.replace(self.destination)
        hash_path = self.output / "video-framehash.txt"
        hash_path.write_bytes(decoded)
        self.log_path.write_bytes(decode_log)
        return dict(file=self.destination.name, codec="h264", encoder="h264_mf", hardware_encoding=False,
                    fps=self.rate_text, frame_count=len(timestamps), duration_s=len(timestamps) / float(self.rate),
                    decoded_timestamps_s=timestamps, sha256=hashlib.sha256(self.destination.read_bytes()).hexdigest(),
                    ffmpeg_sha256=hashlib.sha256(self.ffmpeg.read_bytes()).hexdigest(),
                    decoded_frame_sha256=[row[5] for row in rows], decoded_dimensions=list(dimensions),
                    ffmpeg_version=run_tool([self.ffmpeg, "-version"], self.ffmpeg).decode("utf-8", errors="replace").splitlines()[0])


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
