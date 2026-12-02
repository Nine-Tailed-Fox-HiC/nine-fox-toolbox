#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""人像方向矫正 + 人脸对齐（OpenCV 5 的 YuNet 检测器）

为什么不直接用 alpha 包围盒：横躺/侧躺的照片（手机自拍常见）包围盒是横的，
按它裁出来的"证件照"是歪的。这里先在 0/90/180/270 四个方向各检测一次，
取"检出人脸置信度最高"的方向做矫正，再按人脸框算裁剪。

依赖模型：ai\\models\\face_detection_yunet_2023mar.onnx（227 KB，随包分发）

对外：
    face_orient(img) -> (rotated_img, info)
    crop_id_photo(img, target=(295,413)) -> (out_img, info)
"""
import os

import cv2
import numpy as np

_HERE = os.path.dirname(os.path.abspath(__file__))
_MODEL_CANDIDATES = [
    os.path.join(_HERE, os.pardir, "ai", "models", "face_detection_yunet_2023mar.onnx"),
    os.path.join(_HERE, "face_detection_yunet_2023mar.onnx"),
    r"A:\工作区\photoshop\dist\PS-九尾\ai\models\face_detection_yunet_2023mar.onnx",
]
_DET = None


def _ascii_safe(path):
    """OpenCV 的 ONNX 导入器打不开含中文的路径（实测 ASCII 能读、CJK 报
    Can't read ONNX file），所以把模型复制到纯 ASCII 目录再加载。"""
    if all(ord(ch) < 128 for ch in path):
        return path
    import shutil

    # 优先用 A 盘的纯 ASCII 缓存（C 盘只读原则，见 A:\工作区\AGENTS.md）
    for base in (os.environ.get("YG_CACHE"), r"A:\yg-cache", os.environ.get("ProgramData"), r"C:\Windows\Temp"):
        if not base or not all(ord(ch) < 128 for ch in base):
            continue
        dst_dir = os.path.join(base, "yg")
        try:
            os.makedirs(dst_dir, exist_ok=True)
            dst = os.path.join(dst_dir, os.path.basename(path))
            if not os.path.isfile(dst) or os.path.getsize(dst) != os.path.getsize(path):
                shutil.copy(path, dst)
            return dst
        except Exception:
            continue
    return path


def _detector(w, h):
    """YuNet 的输入尺寸要跟着图片走，每次按尺寸取（内部做了缓存判断）。"""
    global _DET
    model = next((p for p in _MODEL_CANDIDATES if os.path.isfile(p)), None)
    if not model:
        raise RuntimeError("找不到 YuNet 模型 face_detection_yunet_2023mar.onnx")
    model = _ascii_safe(model)
    if _DET is None:
        _DET = [cv2.FaceDetectorYN.create(model, "", (w, h), 0.6, 0.3, 5000), (w, h)]
    elif _DET[1] != (w, h):
        _DET[0].setInputSize((w, h))
        _DET[1] = (w, h)
    return _DET[0]


def _detect(rgb):
    """返回 (最可信人脸的 (x,y,w,h), 置信度, landmarks 或 None)

    YuNet 每行 15 列：bbox(4) + 5 个关键点(10) + score(1)，
    关键点顺序是 右眼、左眼、鼻尖、右嘴角、左嘴角。
    """
    h, w = rgb.shape[:2]
    det = _detector(w, h)
    _, faces = det.detect(rgb)  # YuNet 吃 BGR，OpenCV 里 rgb 变量实际是 BGR
    if faces is None or len(faces) == 0:
        return None, 0.0, None
    best = max(faces, key=lambda f: float(f[-1]))
    x, y, fw, fh = [int(v) for v in best[:4]]
    pts = [(float(best[i]), float(best[i + 1])) for i in range(4, 14, 2)]
    return (x, y, fw, fh), float(best[-1]), pts


def _upright(pts, box):
    """脸是否正立：正立时眼睛在鼻子上方、鼻子在嘴上方（图像 y 向下）。

    只用 y 的相对顺序打分，这样横躺/倒立/侧脸都能判出来：
    返回 (嘴/下巴 y - 眼睛 y) / 脸高，越大越正。
    """
    if not pts or not box or box[3] <= 0:
        return -1.0
    eye_y = (pts[0][1] + pts[1][1]) / 2.0
    mouth_y = (pts[3][1] + pts[4][1]) / 2.0
    nose_y = pts[2][1]
    score = (mouth_y - eye_y) / float(box[3])
    # 眼睛必须在鼻子上方、鼻子必须在嘴上方的组合最稳
    if not (eye_y < nose_y < mouth_y):
        score *= 0.3
    return score


_ROT = {0: None, 90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180,
        270: cv2.ROTATE_90_COUNTERCLOCKWISE}


def face_orient(img):
    """四方向里挑"检出人脸且脸最正立"的方向，返回转正后的 PIL 图 + 元信息。"""
    bgr0 = cv2.cvtColor(np.array(img.convert("RGB")), cv2.COLOR_RGB2BGR)
    best = (0, None, 0.0, None, -9.0)
    for rot in (0, 90, 270, 180):
        bgr = bgr0 if _ROT[rot] is None else cv2.rotate(bgr0, _ROT[rot])
        box, score, pts = _detect(bgr)
        if not box:
            continue
        up = _upright(pts, box)
        # 先看是否正立，再看置信度
        key = (up, score)
        if key > (best[4], best[2]):
            best = (rot, box, score, pts, up)
    rot, box, score, _pts, up = best
    out = img.convert("RGB") if rot == 0 else img.convert("RGB").rotate(-rot, expand=True)
    return out, {"rot": rot, "score": round(score, 3), "upright": round(up, 3),
                 "box": box, "faces": 1 if box else 0}


def crop_id_photo(img, target=(295, 413), face_ratio=0.42, head_room=0.20):
    """按人脸位置裁证件照；检测不到人脸就退回居中按比例裁。"""
    from PIL import Image

    img2, info = face_orient(img)
    W, H = img2.size
    ratio = target[0] / target[1]
    box = info["box"]
    if box:
        fx, fy, fw, fh = box
        crop_w = int(fw / face_ratio)
        crop_h = int(crop_w / ratio)
        cx = fx + fw // 2
        # 头顶留白：从人脸框上沿再往上留 head_room 个画面高
        top = int(fy - crop_h * head_room)
        left = int(cx - crop_w / 2)
    else:
        crop_w = W
        crop_h = int(crop_w / ratio)
        left = 0
        top = int((H - crop_h) * 0.15) if H > crop_h else 0
    crop_w = min(crop_w, W)
    crop_h = min(crop_h, H)
    left = max(0, min(left, W - crop_w))
    top = max(0, min(top, H - crop_h))
    out = img2.crop((left, top, left + crop_w, top + crop_h)).resize(target, Image.LANCZOS)
    info.update({"crop": [left, top, crop_w, crop_h]})
    return out, info
