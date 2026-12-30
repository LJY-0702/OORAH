"""Read a saved MCP validation asset in a fresh Unreal Editor commandlet process."""

import hashlib
import json
import os
from pathlib import Path

import unreal


def main():
    expected_path = Path(os.environ["BASTION_MCP_EXPECTATION_FILE"])
    expected = json.loads(expected_path.read_text(encoding="utf-8-sig"))
    report = {"status": "failed", "pid": os.getpid(), "asset_path": expected["asset_path"]}
    try:
        assets = unreal.get_editor_subsystem(unreal.EditorAssetSubsystem)
        asset = assets.load_asset(expected["asset_path"])
        if asset is None:
            raise RuntimeError(f"Asset could not be loaded from disk: {expected['asset_path']}")
        class_name = asset.get_class().get_name()
        if class_name != expected["expected_class"]:
            raise RuntimeError(f"Expected {expected['expected_class']}, got {class_name}")
        tags = {
            key: assets.get_metadata_tag(asset, key)
            for key in expected["expected_tags"]
        }
        if tags != expected["expected_tags"]:
            raise RuntimeError(f"Persisted metadata differs: {tags}")
        report.update(
            status="passed",
            asset_class=class_name,
            metadata=tags,
            asset_sha256=hashlib.sha256(Path(expected["asset_file"]).read_bytes()).hexdigest(),
            engine_version=unreal.SystemLibrary.get_engine_version(),
        )
        unreal.log("BASTION_FOUNDATION_PERSISTENCE: passed")
    except Exception as error:
        report["error"] = str(error)
        raise
    finally:
        Path(expected["report_path"]).write_text(
            json.dumps(report, indent=2) + "\n", encoding="utf-8"
        )


main()
