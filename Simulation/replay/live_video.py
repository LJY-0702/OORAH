"""Bounded PNG-to-H264 pipe; encoding begins while the world is still advancing."""
from fractions import Fraction
import hashlib
from pathlib import Path
import re
import subprocess
from replay.video import VideoError, run_tool


class LiveVideo:
    def __init__(self, output, ffmpeg, fps, width, height, expected_frames=None):
        self.output, self.ffmpeg = Path(output), Path(ffmpeg)
        self.fps, self.width, self.height, self.expected = fps, width, height, expected_frames
        self.count = 0
        self.pending = self.output / 'preview.pending.mp4'
        self.final = self.output / 'preview.mp4'
        if self.pending.exists() or self.final.exists():
            raise VideoError('video_output_exists', self.output, 'Use a new output directory')
        self.log = (self.output / 'video-stream.log').open('wb')
        command = [str(self.ffmpeg), '-hide_banner', '-loglevel', 'error', '-nostdin',
            '-f', 'image2pipe', '-vcodec', 'png', '-framerate', str(fps), '-i', 'pipe:0', '-an',
            '-c:v', 'h264_mf', '-hw_encoding', '0', '-b:v', '8M', '-pix_fmt', 'nv12',
            '-fps_mode', 'cfr']
        if expected_frames is not None:
            command += ['-frames:v', str(expected_frames)]
        command += ['-movflags', '+faststart', str(self.pending)]
        self.process = subprocess.Popen(command,
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=self.log,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))

    def write(self, png):
        if (self.expected is not None and self.count >= self.expected) or self.process.poll() is not None:
            raise VideoError('video_stream_failed', self.output, 'Encoder stopped or received too many frames')
        try:
            self.process.stdin.write(Path(png).read_bytes())
            self.process.stdin.flush()
        except (OSError, BrokenPipeError) as error:
            raise VideoError('video_stream_failed', self.output, str(error)) from error
        self.count += 1

    def finish(self):
        self.process.stdin.close()
        try:
            code = self.process.wait(timeout=120)
        except subprocess.TimeoutExpired as error:
            self.abort()
            raise VideoError('video_finalize_timeout', self.output, 'Encoder did not finalize in 120 seconds') from error
        self.log.close()
        if code or self.count == 0 or (self.expected is not None and self.count != self.expected):
            raise VideoError('video_stream_failed', self.output, 'Encoder failed or frame count disagrees')
        raw = run_tool([self.ffmpeg, '-hide_banner', '-nostdin', '-xerror', '-err_detect', 'explode',
                        '-i', self.pending, '-map', '0:v:0', '-an', '-fps_mode', 'passthrough',
                        '-f', 'framehash', '-hash', 'sha256', '-'], self.pending)
        text = raw.decode('utf-8')
        dimensions = tuple(map(int, re.search(r'^#dimensions 0: (\d+)x(\d+)$', text, re.M).groups()))
        timebase = Fraction(re.search(r'^#tb 0: (\d+/\d+)$', text, re.M).group(1))
        rows = [[v.strip() for v in line.split(',')] for line in text.splitlines() if line and not line.startswith('#')]
        if dimensions != (self.width, self.height) or len(rows) != self.count:
            raise VideoError('invalid_encoded_video', self.pending, 'Decoded video size/count mismatch')
        timestamps = [float(int(row[2]) * timebase) for row in rows]
        if any(abs(t - i / self.fps) >= 1e-5 for i, t in enumerate(timestamps)) or any(abs(float(int(row[3])*timebase)-1/self.fps)>=1e-5 for row in rows):
            raise VideoError('invalid_encoded_video', self.pending, 'Decoded timing/duration mismatch')
        self.pending.replace(self.final)
        (self.output / 'video-framehash.txt').write_bytes(raw)
        return dict(file='preview.mp4', codec='h264', encoder='h264_mf', hardware_encoding=False,
                    fps=f'{self.fps}/1', frame_count=self.count, duration_s=self.count/self.fps,
                    decoded_dimensions=list(dimensions), decoded_timestamps_s=timestamps,
                    sha256=hashlib.sha256(self.final.read_bytes()).hexdigest(),
                    encoded_during_world_run=getattr(self,'world_running_at_start',True))

    def abort(self):
        if self.process.poll() is None:
            self.process.kill()
            self.process.wait()
        if not self.process.stdin.closed:
            self.process.stdin.close()
        if not self.log.closed:
            self.log.close()
