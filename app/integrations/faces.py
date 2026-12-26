"""Turns a photo of a face into numbers that can be compared. Runs on our own server; no photo and
no numbers go to anyone else.

The numbers are personal data that cannot be changed like a password: never log or export them.
"""

import threading
from functools import lru_cache
from pathlib import Path
from typing import Protocol

import cv2
import numpy as np
import numpy.typing as npt

from app.core.config import get_settings
from app.core.errors import AppError, Busy

MODEL = "sface-2021dec"  # numbers of another model cannot be compared with these
SIZE = 128
MAX_SIDE = 2000  # pixels; the pages send at most 800
WORK_SIDE = 800
SMALLEST = 80  # a face this many pixels wide or less is too far away
CERTAIN = 0.8  # that it is a face at all
Vector = npt.NDArray[np.float32]


class FaceReader(Protocol):
    def read(self, photo: bytes) -> Vector: ...


class OpenCvFaces:
    def __init__(self, folder: Path) -> None:
        cv2.setNumThreads(1)  # many people at once: one core for each photo
        detector = folder / "face_detection_yunet_2023mar.onnx"
        recogniser = folder / "face_recognition_sface_2021dec.onnx"
        if not (detector.exists() and recogniser.exists()):
            raise FileNotFoundError("run scripts/get_models.py first")
        self.detector = cv2.FaceDetectorYN.create(str(detector), "", (320, 320), CERTAIN)
        self.recogniser = cv2.FaceRecognizerSF.create(str(recogniser), "")
        self.lock = threading.Lock()  # the networks are not safe to share between threads

    def read(self, photo: bytes) -> Vector:
        """128 numbers of length 1. Refuses a photo without one clear face in front."""
        picture = cv2.imdecode(np.frombuffer(photo, np.uint8), cv2.IMREAD_COLOR)
        if picture is None:
            raise AppError("photo_invalid")
        height, width = picture.shape[:2]
        scale = min(1.0, WORK_SIDE / max(height, width))
        if scale < 1:
            picture = cv2.resize(picture, (max(1, int(width * scale)), max(1, int(height * scale))))
            height, width = picture.shape[:2]
        with self.lock:
            self.detector.setInputSize((width, height))
            _, faces = self.detector.detect(picture)
            if faces is None or not len(faces):
                raise AppError("no_face")
            # People queue behind each other: the nearest counts, if it is clearly the nearest.
            nearest, *others = sorted(faces, key=lambda face: -float(face[2]))
            if nearest[2] < SMALLEST:
                raise AppError("face_far")
            if others and others[0][2] * 1.4 > nearest[2]:
                raise AppError("many_faces")
            found = self.recogniser.feature(self.recogniser.alignCrop(picture, nearest))
        vector = np.asarray(found, np.float32).ravel()
        return np.asarray(vector / np.linalg.norm(vector), np.float32)


@lru_cache
def _reader() -> OpenCvFaces:
    return OpenCvFaces(Path(get_settings().face_models_dir))


def get_face_reader() -> FaceReader:
    try:
        return _reader()
    except FileNotFoundError as exc:
        raise Busy("face_off") from exc
