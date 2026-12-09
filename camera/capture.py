import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory


def capture_image(camera_index, output_dir=None):
    try:
        import cv2
    except ImportError as exc:
        raise RuntimeError(
            "OpenCV 无法导入，请检查 opencv-python 安装。"
        ) from exc

    try:
        camera = cv2.VideoCapture(camera_index)
        try:
            if not camera.isOpened():
                raise RuntimeError(f"摄像头 {camera_index} 打不开。")

            ok, frame = camera.read()
            captured_at = datetime.now().astimezone()
        finally:
            camera.release()

        if not ok or frame is None:
            raise RuntimeError("摄像头已打开，但没有读到画面。")

        encoded, jpg = cv2.imencode(".jpg", frame)
        if not encoded:
            raise RuntimeError("图片编码失败。")

    except cv2.error as exc:
        raise RuntimeError(
            f"OpenCV 取图或编码失败：{exc}"
        ) from exc

    image_id = captured_at.strftime("CAM_%Y%m%d_%H%M%S_%f")

    try:
        folder = Path.home() / "rover_captures" if output_dir is None else Path(output_dir).expanduser()
        folder = folder.resolve()
        path = folder / f"{image_id}.jpg"
        # 自动创建保存目录，包括尚不存在的上级目录
        folder.mkdir(parents=True, exist_ok=True)

        with TemporaryDirectory(dir=folder) as staging_folder:
            staged_image = Path(staging_folder) / path.name
            staged_image.write_bytes(jpg.tobytes())
            staged_image.replace(path)

    except OSError as exc:
        raise RuntimeError(f"图片保存失败：{exc}") from exc

    return {
        "ok": True,
        "image_id": image_id,
        "captured_at": captured_at.isoformat(timespec="microseconds"),
        "image_path": str(path),
        "error": None,
    }


def main():
    parser = argparse.ArgumentParser(
        description="拍摄一张照片并输出 JSON 结果。"
    )
    parser.add_argument(
        "--camera-index",
        type=int,
        default=0,
        help="摄像头编号，默认为 0",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        help="照片保存目录，默认为当前用户目录下的 rover_captures",
    )
    args = parser.parse_args()

    # 倒计时输出到 stderr，最终 JSON 输出到 stdout
    for seconds in (3, 2, 1):
        print(
            f"{seconds} 秒后拍照",
            file=sys.stderr,
            flush=True,
        )
        time.sleep(1)

    try:
        result = capture_image(args.camera_index, output_dir=args.output_dir)
    except RuntimeError as exc:
        result = {
            "ok": False,
            "image_id": None,
            "captured_at": None,
            "image_path": None,
            "error": str(exc),
        }

    sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False))

    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
