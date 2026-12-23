"""The plate picture people see: the plate fills it, upright.

The crop used for *reading* keeps a wide margin (``PLATE_CROP_PAD``) because
the reader likes some background. Shown on a screen, that margin was bumper
and grille, and the plate filled about half of the box. This module makes the
picture for people only; nothing here is ever sent to the plate reader.

1. Look for the plate's own four corners close to the detector's box, by the
   plate's background colour (any colour: yellow, white, red, dirty, at night).
2. When they are found and agree with the detector, straighten the plate so it
   fills the picture edge to edge.
3. Otherwise cut the detector's box with a small margin.

Straightening is refused whenever it would cut noticeably inside the
detector's box: a character at the edge matters more than a square picture.
"""

from __future__ import annotations

import math

MARGIN = 0.05                # kept around the plate, share of its size
SEARCH_MARGIN = 0.24         # how far around the box the corners may be
MAX_INWARD = 0.07            # a corner this far inside the box would cut characters
MIN_OVERLAP = 0.72
MAX_TILT_DEGREES = 25.0
MAX_SKEW_DEGREES = 10.0
OUTPUT_WIDTH = 320
_WORK_WIDTH = 320


def find_corners(region, box):
    """Corners (top-left, top-right, bottom-right, bottom-left) or None.

    ``region`` is a BGR picture around the plate, ``box`` the detector's
    x1, y1, x2, y2 inside it.
    """
    import cv2
    import numpy as np

    height, width = region.shape[:2]
    if width < 24 or height < 12:
        return None
    scale = _WORK_WIDTH / float(width)
    small = cv2.resize(region, (_WORK_WIDTH, max(1, int(height * scale))),
                       interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR)
    x1, y1, x2, y2 = (float(v) * scale for v in box)
    box_w, box_h = x2 - x1, y2 - y1
    if box_w < 20 or box_h < 10:
        return None
    lab = cv2.cvtColor(cv2.GaussianBlur(small, (5, 5), 0), cv2.COLOR_BGR2LAB).astype(np.float32)
    rows, cols = lab.shape[:2]
    middle = lab[int(y1 + .12 * box_h):int(y2 - .12 * box_h), int(x1 + .12 * box_w):int(x2 - .12 * box_w)].reshape(-1, 3)
    around = np.ones((rows, cols), bool)
    around[max(0, int(y1) - 6):int(y2) + 6, max(0, int(x1) - 6):int(x2) + 6] = False
    if len(middle) < 50 or int(around.sum()) < 50:
        return None
    # The plate's background is the brighter half of its middle; characters are darker.
    background = np.median(middle[middle[:, 0] >= np.median(middle[:, 0])], axis=0)
    distance = np.sqrt((((lab - background) * np.array([.6, 1.0, 1.0], np.float32)) ** 2).sum(axis=2))
    distance = np.clip(distance * 2, 0, 255).astype(np.uint8)
    limit, _ = cv2.threshold(distance, 0, 255, cv2.THRESH_OTSU)
    mask = (distance <= limit).astype(np.uint8) * 255
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    close = max(5, int(box_h * .14)) | 1          # bridges the characters
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((close, close), np.uint8))
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

    box_area = box_w * box_h
    best = None
    for contour in contours:
        area = float(cv2.contourArea(contour))
        if not box_area * .5 <= area <= box_area * 1.25:
            continue
        hull = cv2.convexHull(contour)
        hull_area = float(cv2.contourArea(hull))
        perimeter = cv2.arcLength(hull, True)
        quad = None
        for epsilon in (.02, .03, .04, .05, .06, .08):
            approx = cv2.approxPolyDP(hull, perimeter * epsilon, True)
            if len(approx) == 4:
                quad = approx.reshape(4, 2).astype(np.float32)
                break
        if quad is None or area < .85 * hull_area or cv2.contourArea(quad) < .9 * hull_area:
            continue
        sums, diffs = quad.sum(axis=1), quad[:, 0] - quad[:, 1]
        order = [int(sums.argmin()), int(diffs.argmax()), int(sums.argmax()), int(diffs.argmin())]
        if len(set(order)) < 4:
            continue
        points = quad[order]
        left, top = points.min(axis=0)
        right, bottom = points.max(axis=0)
        if (left > x1 + MAX_INWARD * box_w or right < x2 - MAX_INWARD * box_w
                or top > y1 + MAX_INWARD * box_h or bottom < y2 - MAX_INWARD * box_h):
            continue
        shared = max(0.0, min(right, x2) - max(left, x1)) * max(0.0, min(bottom, y2) - max(top, y1))
        overlap = shared / ((right - left) * (bottom - top) + box_area - shared)
        upper, lower = _tilt(points[0], points[1]), _tilt(points[3], points[2])
        if overlap < MIN_OVERLAP or max(abs(upper), abs(lower)) > MAX_TILT_DEGREES or abs(upper - lower) > MAX_SKEW_DEGREES:
            continue
        if best is None or overlap > best[0]:
            best = (overlap, points / scale)
    return None if best is None else best[1]


def _tilt(a, b) -> float:
    return math.degrees(math.atan2(float(b[1] - a[1]), float(b[0] - a[0])))


def fill_with_plate(frame, box):
    """``frame`` cut to its plate (BGR). ``box`` is x1, y1, x2, y2 in the frame."""
    import cv2
    import numpy as np

    height, width = frame.shape[:2]
    x1, y1, x2, y2 = (float(v) for v in box)
    pad_x, pad_y = max(4, (x2 - x1) * SEARCH_MARGIN), max(4, (y2 - y1) * SEARCH_MARGIN)
    left, top = max(0, int(x1 - pad_x)), max(0, int(y1 - pad_y))
    region = frame[top:min(height, int(y2 + pad_y) + 1), left:min(width, int(x2 + pad_x) + 1)]
    corners = find_corners(region, (x1 - left, y1 - top, x2 - left, y2 - top))
    if corners is not None:
        centre = corners.mean(axis=0)
        corners = centre + (corners - centre) * (1 + 2 * MARGIN)
        side = np.linalg.norm
        plate_w = float(side(corners[1] - corners[0]) + side(corners[2] - corners[3])) / 2
        plate_h = float(side(corners[3] - corners[0]) + side(corners[2] - corners[1])) / 2
        grow = max(1.0, OUTPUT_WIDTH / max(plate_w, 1.0))
        out_w, out_h = max(8, int(plate_w * grow)), max(8, int(plate_h * grow))
        target = np.array([[0, 0], [out_w - 1, 0], [out_w - 1, out_h - 1], [0, out_h - 1]], np.float32)
        matrix = cv2.getPerspectiveTransform(corners.astype(np.float32), target)
        return cv2.warpPerspective(region, matrix, (out_w, out_h), flags=cv2.INTER_CUBIC,
                                   borderMode=cv2.BORDER_REPLICATE)
    pad_x, pad_y = max(2, (x2 - x1) * MARGIN), max(2, (y2 - y1) * MARGIN)
    cut = frame[max(0, int(y1 - pad_y)):min(height, int(y2 + pad_y) + 1),
                max(0, int(x1 - pad_x)):min(width, int(x2 + pad_x) + 1)]
    if cut.shape[1] < OUTPUT_WIDTH and cut.size:
        grow = OUTPUT_WIDTH / float(cut.shape[1])
        cut = cv2.resize(cut, (OUTPUT_WIDTH, max(1, int(cut.shape[0] * grow))), interpolation=cv2.INTER_CUBIC)
    return cut
