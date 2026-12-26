"""Fetch the two open face models from OpenCV Zoo into models/, and check that they are the right
files. Needs only Python itself. Safe to run again.

YuNet finds a face (MIT licence); SFace turns it into 128 numbers (Apache 2.0).
"""

import hashlib
import sys
import urllib.request
from pathlib import Path

SOURCE = "https://github.com/opencv/opencv_zoo/raw/main/models/"
FILES = {
    "face_detection_yunet_2023mar.onnx": (
        "face_detection_yunet/",
        "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4",
    ),
    "face_recognition_sface_2021dec.onnx": (
        "face_recognition_sface/",
        "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79",
    ),
}


def main(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for name, (part, expected) in FILES.items():
        target = folder / name
        if target.exists() and hashlib.sha256(target.read_bytes()).hexdigest() == expected:
            print(name, "is there")
            continue
        with urllib.request.urlopen(SOURCE + part + name, timeout=120) as answer:  # noqa: S310
            content = answer.read()
        if hashlib.sha256(content).hexdigest() != expected:
            sys.exit(f"{name}: not the expected file, nothing saved")
        target.write_bytes(content)
        print(name, "saved")


if __name__ == "__main__":
    main(Path(sys.argv[1] if len(sys.argv) > 1 else "models"))
