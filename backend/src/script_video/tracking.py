"""Small, offline NanoDet detector and shot-local subject association."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np


@dataclass(frozen=True)
class Subject:
    label: int
    score: float
    left: float
    right: float
    top: float
    bottom: float

    @property
    def center(self):
        return (self.left + self.right) / 2

    @property
    def importance(self):
        area = (self.right - self.left) * (self.bottom - self.top)
        return self.score * area ** .35 * (1.3 if self.label == 0 else 1)


class Detector:
    """Input is a 416-square RGB letterbox. Outputs use source-normalized bounds."""

    def __init__(self):
        self.net = cv2.dnn.readNet(str(Path(__file__).with_name('models') / 'nanodet.onnx'))

    def detect(self, rgb, rect):
        image = rgb.astype(np.float32)
        image -= (103.53, 116.28, 123.675)
        image /= (57.375, 57.12, 58.395)
        self.net.setInput(cv2.dnn.blobFromImage(image))
        outputs = self.net.forward(self.net.getUnconnectedOutLayersNames())
        boxes, scores, labels = [], [], []
        for stride, classes, distances in zip((8, 16, 32, 64), outputs[::2], outputs[1::2]):
            classes = classes.reshape(-1, 80)
            confidence = classes.max(axis=1)
            rows = np.flatnonzero(confidence > .32)
            if not rows.size:
                continue
            logits = distances.reshape(-1, 4, 8)[rows]
            weights = np.exp(logits - logits.max(axis=2, keepdims=True))
            offsets = (weights @ np.arange(8)) / weights.sum(axis=2) * stride
            cy, cx = np.divmod(rows, 416 // stride)
            centers = np.column_stack((cx, cy)) * stride + (stride - 1) / 2
            boxes.extend(np.column_stack((centers - offsets[:, :2], offsets[:, :2] + offsets[:, 2:])).tolist())
            scores.extend(confidence[rows].tolist())
            labels.extend(classes[rows].argmax(axis=1).tolist())

        x0, y0, width, height = rect
        subjects = []
        for i in np.ravel(cv2.dnn.NMSBoxes(boxes, scores, .32, .55)):
            x, y, w, h = boxes[i]
            left, right = np.clip([(x-x0)/width, (x+w-x0)/width], 0, 1)
            top, bottom = np.clip([(y-y0)/height, (y+h-y0)/height], 0, 1)
            if right > left and bottom-top > .045:
                subjects.append(Subject(labels[i], scores[i], left, right, top, bottom))
        return subjects


class SubjectTrack:
    def __init__(self):
        self.previous = None

    def region(self, subjects, at):
        if not subjects:
            self.previous = None
            return None
        def rank(subject):
            prior = self.previous
            continuity = 0
            if prior and subject.label == prior.label:
                distance = abs(prior.center-subject.center) + abs(prior.bottom-subject.bottom)
                continuity = max(0, 1-distance/.35)
            return subject.importance * (1 + .6*continuity)

        primary = max(subjects, key=rank)
        self.previous = primary
        # Protect other prominent participants, even when they are far from the target.
        important = [s for s in subjects if s.importance >= .65*primary.importance]
        left = min(s.left for s in important)
        right = max(s.right for s in important)
        return {'time': at, 'x': float((left+right)/2), 'width': float(right-left)}
