"""Replay independently sampled local world truth through BASTION's Shipping CLI."""
import argparse
import copy
import hashlib
import json
import math
from pathlib import Path
import struct
import subprocess
import sys
import time

if __package__:
    from .video import VideoError, VideoStream, encode
    from .annotations import AnnotationError, frame_annotation
else:
    # The bundled isolated Python runtime does not add the script directory.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from video import VideoError, VideoStream, encode
    from annotations import AnnotationError, frame_annotation


class ReplayError(Exception):
    def __init__(self, code, location, message):
        self.detail = dict(code=code, location=str(location), message=message)
        super().__init__(message)


def number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def read_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as error:
        raise ReplayError("input_unreadable", path, str(error)) from error


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_json(path, value):
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def load_inputs(scene_path, samples_path):
    scene = read_json(scene_path)
    if not isinstance(scene, dict) or type(scene.get("schema_version")) is not int or scene["schema_version"] != 1:
        raise ReplayError("invalid_scene", scene_path, "Expected scene version 1")
    objects = scene.get("objects")
    if not isinstance(objects, list) or not 1 <= len(objects) <= 255:
        raise ReplayError("invalid_scene", scene_path, "Expected 1..255 model references")
    ids = set()
    for index, obj in enumerate(objects):
        location = f"{scene_path}#/objects/{index}"
        if not isinstance(obj, dict):
            raise ReplayError("invalid_scene", location, "Expected an object")
        label = obj.get("instance_id")
        if type(label) is not int or not 1 <= label <= 255 or label in ids:
            raise ReplayError("invalid_scene", location, "Expected unique integer instance_id 1..255")
        if not isinstance(obj.get("package"), str) or not obj["package"] or type(obj.get("required")) is not bool:
            raise ReplayError("invalid_scene", location, "Expected package path and required flag")
        ids.add(label)
        obj["package"] = str((scene_path.parent / obj["package"]).resolve())
    try:
        if samples_path.stat().st_size > 4 * 1024 * 1024:
            raise ReplayError("samples_too_large", samples_path, "Maximum input is 4 MiB")
        lines = samples_path.read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeError) as error:
        raise ReplayError("input_unreadable", samples_path, str(error)) from error
    if not 1 <= len(lines) <= 300:
        raise ReplayError("invalid_samples", samples_path, "Expected 1..300 JSONL samples")
    samples, previous_time = [], -1
    for index, line in enumerate(lines):
        location = f"{samples_path}#line={index+1}"
        try:
            sample = json.loads(line)
        except ValueError as error:
            raise ReplayError("invalid_sample", location, str(error)) from error
        if not isinstance(sample, dict) or type(sample.get("schema_version")) is not int or sample["schema_version"] != 1 or type(sample.get("frame_index")) is not int or sample["frame_index"] != index:
            raise ReplayError("invalid_sample", location, "Version 1 and consecutive frame_index starting at 0 required")
        timestamp = sample.get("timestamp_s")
        if not number(timestamp) or timestamp < 0 or timestamp <= previous_time:
            raise ReplayError("invalid_sample", location, "Finite nonnegative strictly increasing timestamps required")
        states = sample.get("objects")
        if not isinstance(states, list):
            raise ReplayError("invalid_sample", location, "Expected object states")
        found = set()
        for state in states:
            if not isinstance(state, dict) or type(state.get("instance_id")) is not int or state["instance_id"] in found:
                raise ReplayError("invalid_sample", location, "Expected unique object state IDs")
            found.add(state["instance_id"])
            for key in ("position_m", "rotation_deg"):
                vector = state.get(key)
                if not isinstance(vector, list) or len(vector) != 3 or not all(number(v) for v in vector):
                    raise ReplayError("invalid_sample", location, f"{key} must contain three finite numbers")
        if found != ids:
            raise ReplayError("invalid_sample", location, "Every declared instance must have exactly one state")
        samples.append(sample)
        if 'camera' in sample:
            camera=sample['camera']
            if not isinstance(camera,dict) or any(not isinstance(camera.get(key),list) or len(camera[key])!=3 or not all(number(v) for v in camera[key]) for key in ('position_m','rotation_deg')) or not number(camera.get('horizontal_fov_deg')) or not 1<camera['horizontal_fov_deg']<170:
                raise ReplayError('invalid_sample',location,'Per-frame camera requires finite pose and field of view in (1,170) degrees')
        previous_time = timestamp
    return scene, samples


def png_size(path):
    with path.open("rb") as stream:
        header = stream.read(24)
    if len(header) != 24 or header[:8] != b"\x89PNG\r\n\x1a\n" or header[12:16] != b"IHDR":
        raise ReplayError("invalid_output", path, "Expected PNG header")
    return struct.unpack(">II", header[16:24])


def replay(scene_path, samples_path, runtime, output, timeout=180, ffmpeg=None, fps=None, continuous=False):
    scene_path, samples_path, runtime, output = [Path(p).resolve() for p in (scene_path, samples_path, runtime, output)]
    scene, samples = load_inputs(scene_path, samples_path)
    if not runtime.is_file():
        raise ReplayError("runtime_missing", runtime, "Shipping executable missing")
    if ffmpeg is not None and not Path(ffmpeg).is_file():
        raise ReplayError("video_tool_missing", ffmpeg, "Run Setup-VideoEncoder.ps1 first")
    if not number(timeout) or timeout <= 0:
        raise ReplayError("invalid_timeout", "timeout", "Expected positive seconds")
    if continuous:
        return replay_continuous(scene_path, samples_path, runtime, output, scene, samples, timeout, ffmpeg, fps)
    try:
        output.mkdir(parents=True, exist_ok=False)
    except FileExistsError as error:
        raise ReplayError("output_exists", output, "Choose a new output directory; existing data is never overwritten") from error
    except OSError as error:
        raise ReplayError("output_unwritable", output, str(error)) from error
    manifest = dict(schema_version=1, status="running", scope="sampled frozen local truth replay; no dynamics",
                    source_scene=str(scene_path), source_samples=str(samples_path),
                    source_scene_sha256=sha256(scene_path), source_samples_sha256=sha256(samples_path),
                    runtime_sha256=sha256(runtime), expected_frame_count=len(samples), frames=[], errors=[])
    started = time.monotonic()
    write_json(output / "manifest.json", manifest)
    try:
        inputs = output / "inputs"
        inputs.mkdir()
        jobs = []
        for sample in samples:
            index = sample["frame_index"]
            frame_scene = copy.deepcopy(scene)
            frame_scene["timestamp_s"] = sample["timestamp_s"]
            if 'camera' in sample:
                frame_scene['camera']=copy.deepcopy(sample['camera'])
            for key in ('backgrounds','light_rotation_deg','render_profile'):
                if key in sample:frame_scene[key]=copy.deepcopy(sample[key])
            states = {state["instance_id"]: state for state in sample["objects"]}
            for obj in frame_scene["objects"]:
                state = states[obj["instance_id"]]
                obj["position_m"], obj["rotation_deg"] = state["position_m"], state["rotation_deg"]
            frame_file = inputs / f"frame_{index:06d}.json"
            write_json(frame_file, frame_scene)
            jobs.append(dict(scenario=str(frame_file), output=f"frames/{index:06d}"))
        batch_file = output / "batch.json"
        write_json(batch_file, dict(jobs=jobs))
        arguments = [str(runtime), "/Game/Runtime/BastionRuntime", f"-BastionBatch={batch_file}",
                     "-unattended", "-RenderOffscreen", "-nosound", "-nosplash", "-windowed"]
        try:
            process = subprocess.run(arguments, cwd=runtime.parent, capture_output=True, timeout=timeout,
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except subprocess.TimeoutExpired as error:
            raise ReplayError("runtime_timeout", runtime, f"Replay exceeded {timeout} seconds") from error
        (output / "runtime-stdout.log").write_bytes(process.stdout)
        (output / "runtime-stderr.log").write_bytes(process.stderr)
        manifest["runtime_exit_code"] = process.returncode
        truth_lines, annotation_lines = [], []
        for sample, job in zip(samples, jobs):
            folder = output / job["output"]
            frame = read_json(folder / "manifest.json")
            record = dict(frame_index=sample["frame_index"], timestamp_s=sample["timestamp_s"],
                          status=frame.get("status"), manifest=f"{job['output']}/manifest.json")
            manifest["frames"].append(record)
            if frame.get("status") != "success":
                manifest["errors"].extend(frame.get("errors", []))
                continue
            expected_scene = read_json(Path(job["scenario"]))
            if frame.get("timestamp_s") != sample["timestamp_s"] or frame.get("scenario_definition") != expected_scene or not frame.get("mask_palette_exact"):
                raise ReplayError("sample_mismatch", folder, "Renderer result does not match frozen input sample")
            dimensions = (expected_scene["width"], expected_scene["height"])
            for field in ("rgb", "instance_mask"):
                filename = frame.get(field)
                if filename not in ("rgb_000000.png", "instance_000000.png"):
                    raise ReplayError("invalid_output", folder, "Unexpected frame filename")
                path = folder / filename
                if png_size(path) != dimensions:
                    raise ReplayError("invalid_output", path, "Frame dimensions disagree with input")
                record[field] = f"{job['output']}/{filename}"
                record[f"{field}_sha256"] = sha256(path)
            annotation_lines.append(json.dumps(frame_annotation(folder,sample,expected_scene,frame),ensure_ascii=False))
            truth = copy.deepcopy(sample)
            truth["camera"] = expected_scene["camera"]
            truth["visible_pixel_counts"] = frame["visible_pixel_counts"]
            truth["loaded_instance_ids"] = [package["instance_id"] for package in frame["packages"]]
            truth_lines.append(json.dumps(truth, ensure_ascii=False))
        if process.returncode != 0 or any(frame["status"] != "success" for frame in manifest["frames"]):
            raise ReplayError("sequence_failed", output, "A required frame failed; inspect frame manifests")
        if sha256(runtime) != manifest["runtime_sha256"]:
            raise ReplayError("runtime_changed", runtime, "Renderer changed during replay")
        truth_path = output / "truth.jsonl.tmp"
        truth_path.write_text("\n".join(truth_lines) + "\n", encoding="utf-8")
        truth_path.replace(output / "truth.jsonl")
        manifest["truth"] = "truth.jsonl"
        annotations_path=output/"annotations.jsonl.tmp"
        annotations_path.write_text("\n".join(annotation_lines)+"\n",encoding="utf-8")
        annotations_path.replace(output/"annotations.jsonl")
        manifest["annotations"]="annotations.jsonl"
        manifest["annotations_sha256"]=sha256(output/"annotations.jsonl")
        if ffmpeg is not None:
            manifest["status"] = "exporting"
            write_json(output / "manifest.json", manifest)
            manifest["video"] = encode(output, manifest["frames"], ffmpeg, fps)
        manifest["status"] = "success"
        return manifest
    except (ReplayError, VideoError, AnnotationError) as error:
        manifest["status"] = "failed"
        manifest["errors"].append(error.detail)
        if isinstance(error, (VideoError,AnnotationError)):
            raise ReplayError(**error.detail) from error
        raise
    except (OSError, KeyError, TypeError, ValueError) as error:
        manifest["status"] = "failed"
        manifest["errors"].append(dict(code="replay_failed", location=str(output), message=str(error)))
        raise ReplayError("replay_failed", output, str(error)) from error
    finally:
        manifest["elapsed_seconds"] = round(time.monotonic() - started, 3)
        write_json(output / "manifest.json", manifest)


def replay_continuous(scene_path, samples_path, runtime, output, scene, samples, timeout, ffmpeg, fps):
    """Run one resident Unreal scene and stream its frames to FFmpeg as they arrive."""
    scene_path, samples_path, runtime, output = [Path(p).resolve() for p in (scene_path, samples_path, runtime, output)]
    if ffmpeg is None or not Path(ffmpeg).is_file():
        raise ReplayError("video_tool_missing", ffmpeg or "ffmpeg", "Continuous S01 output requires the bundled FFmpeg encoder")
    for sample in samples:
        for key in ("backgrounds", "light_rotation_deg", "render_profile"):
            if key in sample and sample[key] != samples[0].get(key):
                raise ReplayError("continuous_scene_changed", f"samples/{key}", "This S01 slice keeps backgrounds and render profile resident and unchanged")
    try:
        output.mkdir(parents=True, exist_ok=False)
    except FileExistsError as error:
        raise ReplayError("output_exists", output, "Choose a new run directory; existing data is never overwritten") from error
    except OSError as error:
        raise ReplayError("output_unwritable", output, str(error)) from error
    started = time.monotonic()
    manifest = dict(schema_version=1, status="running", scope="persistent Unreal scene; time-indexed physical samples; MP4 encoded during rendering",
                    source_scene=str(scene_path), source_samples=str(samples_path),
                    source_scene_sha256=sha256(scene_path), source_samples_sha256=sha256(samples_path),
                    runtime_sha256=sha256(runtime), expected_frame_count=len(samples), frames=[], errors=[])
    write_json(output / "manifest.json", manifest)
    native = output / ".native"
    progress_path = native / "sequence-progress.json"
    frame_offset = 0
    encoder = None
    process = None
    stdout_log = output / "runtime-stdout.log"
    stderr_log = output / "runtime-stderr.log"
    try:
        encoder = VideoStream(output, ffmpeg, fps or 30, scene["width"], scene["height"], len(samples))
        arguments = [str(runtime), "/Game/Runtime/BastionRuntime", f"-BastionContinuousScene={scene_path}",
                     f"-BastionContinuousSamples={samples_path}", f"-BastionContinuousOutput={native}",
                     "-unattended", "-RenderOffscreen", "-nosound", "-nosplash", "-windowed"]
        with stdout_log.open("wb") as out, stderr_log.open("wb") as err:
            try:
                process = subprocess.Popen(arguments, cwd=runtime.parent, stdout=out, stderr=err,
                                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except OSError as error:
                raise ReplayError("runtime_start_failed", runtime, str(error)) from error
            deadline = time.monotonic() + timeout
            while True:
                if progress_path.is_file():
                    try:
                        progress = read_json(progress_path)
                        available = min(len(samples), int(progress.get("completed_frames", 0)))
                    except (ReplayError, ValueError, TypeError):
                        available = frame_offset
                    while frame_offset < available:
                        index = frame_offset
                        relative = Path(".native") / "frames" / f"{index:06d}"
                        folder = output / relative
                        frame = read_json(folder / "manifest.json")
                        if frame.get("status") != "success" or frame.get("frame_index") != index:
                            raise ReplayError("continuous_frame_failed", folder, "Native frame is missing or failed")
                        if frame.get("timestamp_s") != samples[index]["timestamp_s"]:
                            raise ReplayError("continuous_frame_mismatch", folder, "Rendered frame timestamp differs from the simulation sample")
                        encoder.write_png(folder / frame["rgb"])
                        frame_offset += 1
                if process.poll() is not None:
                    break
                if time.monotonic() > deadline:
                    process.kill()
                    process.wait()
                    raise ReplayError("runtime_timeout", runtime, f"Continuous run exceeded {timeout} seconds")
                time.sleep(0.05)
            if progress_path.is_file():
                progress = read_json(progress_path)
                available = min(len(samples), int(progress.get("completed_frames", 0)))
                while frame_offset < available:
                    index = frame_offset
                    relative = Path(".native") / "frames" / f"{index:06d}"
                    folder = output / relative
                    frame = read_json(folder / "manifest.json")
                    if frame.get("status") != "success" or frame.get("frame_index") != index:
                        raise ReplayError("continuous_frame_failed", folder, "Native frame is missing or failed")
                    encoder.write_png(folder / frame["rgb"])
                    frame_offset += 1
            manifest["runtime_exit_code"] = process.returncode
        if process.returncode != 0:
            raise ReplayError("sequence_failed", native, f"Persistent renderer exited with code {process.returncode}; inspect runtime logs and native manifest")
        if frame_offset != len(samples):
            raise ReplayError("sequence_incomplete", native, f"Rendered {frame_offset} of {len(samples)} requested frames")
        native_manifest = read_json(native / "manifest.json")
        if native_manifest.get("status") != "success" or native_manifest.get("completed_frames") != len(samples):
            raise ReplayError("sequence_failed", native / "manifest.json", "Native sequence did not finalize successfully")
        if sha256(runtime) != manifest["runtime_sha256"]:
            raise ReplayError("runtime_changed", runtime, "Renderer changed during continuous replay")
        manifest["video"] = encoder.finish()
        encoder = None
        truth_lines, annotation_lines = [], []
        labels = {obj["instance_id"]: index + 1 for index, obj in enumerate(scene["objects"])}
        for sample in samples:
            index = sample["frame_index"]
            relative = Path(".native") / "frames" / f"{index:06d}"
            folder = output / relative
            frame = read_json(folder / "manifest.json")
            expected_scene = copy.deepcopy(scene)
            expected_scene["timestamp_s"] = sample["timestamp_s"]
            expected_scene["camera"] = copy.deepcopy(sample["camera"])
            states = {state["instance_id"]: state for state in sample["objects"]}
            for obj in expected_scene["objects"]:
                state = states[obj["instance_id"]]
                obj["position_m"], obj["rotation_deg"] = state["position_m"], state["rotation_deg"]
            record = dict(frame_index=index, timestamp_s=sample["timestamp_s"], status="success",
                          manifest=(relative / "manifest.json").as_posix())
            dimensions = (expected_scene["width"], expected_scene["height"])
            for field in ("rgb", "instance_mask"):
                filename = frame.get(field)
                expected_filename = "rgb_000000.png" if field == "rgb" else "instance_000000.png"
                if filename != expected_filename:
                    raise ReplayError("invalid_output", folder, "Unexpected continuous frame filename")
                path = folder / filename
                if png_size(path) != dimensions:
                    raise ReplayError("invalid_output", path, "Frame dimensions disagree with input")
                record[field] = (relative / filename).as_posix()
                record[f"{field}_sha256"] = sha256(path)
            annotation_lines.append(json.dumps(frame_annotation(folder, sample, expected_scene, frame), ensure_ascii=False))
            truth = copy.deepcopy(sample)
            truth["camera"] = expected_scene["camera"]
            truth["visible_pixel_counts"] = frame["visible_pixel_counts"]
            truth["loaded_instance_ids"] = [package["instance_id"] for package in frame["packages"]]
            truth_lines.append(json.dumps(truth, ensure_ascii=False))
            manifest["frames"].append(record)
        truth_path = output / "truth.jsonl.tmp"
        truth_path.write_text("\n".join(truth_lines) + "\n", encoding="utf-8")
        truth_path.replace(output / "truth.jsonl")
        manifest["truth"] = "truth.jsonl"
        annotations_path = output / "annotations.jsonl.tmp"
        annotations_path.write_text("\n".join(annotation_lines) + "\n", encoding="utf-8")
        annotations_path.replace(output / "annotations.jsonl")
        manifest["annotations"] = "annotations.jsonl"
        manifest["annotations_sha256"] = sha256(annotations_path.parent / "annotations.jsonl")
        manifest["status"] = "success"
        return manifest
    except (ReplayError, VideoError, AnnotationError) as error:
        manifest["status"] = "failed"
        detail = error.detail
        if isinstance(error, VideoError): detail = dict(code=detail["code"], location=str(detail["location"]), message=detail["message"])
        if isinstance(error, AnnotationError): detail = dict(code=detail["code"], location=str(detail["location"]), message=detail["message"])
        manifest["errors"].append(detail)
        if process and process.poll() is None:
            process.kill()
            process.wait()
        if isinstance(error, (VideoError, AnnotationError)):
            raise ReplayError(**detail) from error
        raise
    except (OSError, KeyError, TypeError, ValueError) as error:
        manifest["status"] = "failed"
        manifest["errors"].append(dict(code="continuous_replay_failed", location=str(output), message=str(error)))
        if process and process.poll() is None:
            process.kill()
            process.wait()
        raise ReplayError("continuous_replay_failed", output, str(error)) from error
    finally:
        if encoder:
            encoder.abort()
        manifest["elapsed_seconds"] = round(time.monotonic() - started, 3)
        write_json(output / "manifest.json", manifest)
if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scene", required=True, type=Path)
    parser.add_argument("--samples", required=True, type=Path)
    parser.add_argument("--runtime", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--timeout", type=float, default=180)
    parser.add_argument("--ffmpeg", type=Path)
    parser.add_argument("--fps", type=float)
    args = parser.parse_args()
    try:
        result = replay(args.scene, args.samples, args.runtime, args.output, args.timeout, args.ffmpeg, args.fps)
        print(json.dumps(dict(status=result["status"], frame_count=len(result["frames"]), output=str(args.output),
                              video=result.get("video", {}).get("file"))))
    except ReplayError as error:
        print(json.dumps(error.detail), file=sys.stderr)
        sys.exit(2)
