import json
import os
import threading
import time
from dataclasses import dataclass
from typing import Any

import cv2
import numpy as np

from core.logger import get_logger
from core.utils.config import get_resource_path, get_user_data_path
from core.utils.onnx_runtime import create_onnx_session
from core.utils.platform_utils import IS_WINDOWS, get_default_user_data_dir

logger = get_logger("face_id_engine")

ARCFACE_DST = np.array(
    [
        [38.2946, 51.6963],
        [73.5318, 51.5014],
        [56.0252, 71.7366],
        [41.5493, 92.3655],
        [70.7299, 92.2041],
    ],
    dtype=np.float32,
)

SCRFD_STRIDES = (8, 16, 32)
SCRFD_NUM_ANCHORS = 2

DEFAULT_MATCH_THRESHOLD = 0.38
ADAPTIVE_ANCHOR_MIN_SIM = 0.44
ADAPTIVE_NOVELTY_MAX_SIM = 0.78
ADAPTIVE_MIN_SHARPNESS = 35.0
ADAPTIVE_COOLDOWN_SEC = 20.0
MAX_ADAPTIVE_EMBEDDINGS = 24
MAX_ANCHOR_EMBEDDINGS = 40
LIVENESS_REAL_THRESHOLD = 0.52
MIN_FACE_PIXEL_SIZE = 36

POSE_SECTORS = ("center", "left", "right", "up", "down")


@dataclass
class DetectedFace:
    bbox: tuple[float, float, float, float]
    score: float
    landmarks: np.ndarray
    yaw: float = 0.0
    pitch: float = 0.0
    sharpness: float = 0.0


@dataclass
class FaceVerificationResult:
    face_detected: bool
    is_owner: bool
    is_live: bool = True
    similarity: float = 0.0
    liveness_score: float = 1.0
    spoof_detected: bool = False
    adaptive_updated: bool = False
    face: DetectedFace | None = None


def _l2_normalize(vec: np.ndarray) -> np.ndarray:
    arr = np.asarray(vec, dtype=np.float32).reshape(-1)
    norm = float(np.linalg.norm(arr))
    if norm <= 1e-12:
        return arr
    return (arr / norm).astype(np.float32, copy=False)


def _softmax(logits: np.ndarray) -> np.ndarray:
    arr = np.asarray(logits, dtype=np.float32).reshape(-1)
    shifted = arr - float(np.max(arr))
    exps = np.exp(shifted)
    denom = float(np.sum(exps))
    if denom <= 1e-12:
        return np.zeros_like(arr)
    return exps / denom


def estimate_head_pose(landmarks: np.ndarray) -> tuple[float, float]:
    pts = np.asarray(landmarks, dtype=np.float32).reshape(5, 2)
    left_eye, right_eye, nose, left_mouth, right_mouth = pts
    eye_mid = (left_eye + right_eye) * 0.5
    mouth_mid = (left_mouth + right_mouth) * 0.5
    eye_dist = max(1.0, float(np.linalg.norm(right_eye - left_eye)))
    yaw = float((nose[0] - eye_mid[0]) / (eye_dist * 0.5))
    face_h = max(1.0, float(mouth_mid[1] - eye_mid[1]))
    pitch = float(((nose[1] - eye_mid[1]) / face_h) - 0.52)
    return yaw, pitch


def classify_pose_sector(yaw: float, pitch: float) -> str:
    if abs(yaw) <= 0.22 and -0.10 <= pitch <= 0.12:
        return "center"
    if abs(yaw) >= abs(pitch) * 1.35:
        return "left" if yaw < 0.0 else "right"
    return "up" if pitch < 0.0 else "down"


def compute_face_sharpness(frame_bgr: np.ndarray, bbox: tuple[float, float, float, float]) -> float:
    h, w = frame_bgr.shape[:2]
    x1 = max(0, min(w - 1, int(bbox[0])))
    y1 = max(0, min(h - 1, int(bbox[1])))
    x2 = max(x1 + 1, min(w, int(bbox[2])))
    y2 = max(y1 + 1, min(h, int(bbox[3])))
    crop = frame_bgr[y1:y2, x1:x2]
    if crop.size == 0:
        return 0.0
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    if gray.shape[0] > 96 or gray.shape[1] > 96:
        gray = cv2.resize(gray, (96, 96), interpolation=cv2.INTER_AREA)
    return float(cv2.Laplacian(gray, cv2.CV_64F).var())


def align_face_arcface(frame_bgr: np.ndarray, landmarks: np.ndarray) -> np.ndarray:
    src = np.asarray(landmarks, dtype=np.float32).reshape(5, 2)
    matrix, _ = cv2.estimateAffinePartial2D(src, ARCFACE_DST, method=cv2.LMEDS)
    if matrix is None:
        x1 = max(0, int(np.min(src[:, 0]) - 20))
        y1 = max(0, int(np.min(src[:, 1]) - 20))
        x2 = min(frame_bgr.shape[1], int(np.max(src[:, 0]) + 20))
        y2 = min(frame_bgr.shape[0], int(np.max(src[:, 1]) + 20))
        crop = frame_bgr[y1:max(y1 + 1, y2), x1:max(x1 + 1, x2)]
        return cv2.resize(crop, (112, 112), interpolation=cv2.INTER_LINEAR)
    return cv2.warpAffine(frame_bgr, matrix, (112, 112), borderValue=(0, 0, 0))


def crop_liveness_patch(
    frame_bgr: np.ndarray,
    bbox: tuple[float, float, float, float],
    scale: float = 2.7,
    out_w: int = 80,
    out_h: int = 80,
) -> np.ndarray:
    src_h, src_w = frame_bgr.shape[:2]
    x1, y1, x2, y2 = bbox
    box_w = max(1.0, float(x2 - x1))
    box_h = max(1.0, float(y2 - y1))
    eff_scale = min((src_h - 1.0) / box_h, min((src_w - 1.0) / box_w, float(scale)))
    new_w = box_w * eff_scale
    new_h = box_h * eff_scale
    center_x = x1 + box_w * 0.5
    center_y = y1 + box_h * 0.5

    left = center_x - new_w * 0.5
    top = center_y - new_h * 0.5
    right = center_x + new_w * 0.5
    bottom = center_y + new_h * 0.5

    if left < 0.0:
        right -= left
        left = 0.0
    if top < 0.0:
        bottom -= top
        top = 0.0
    if right > src_w - 1.0:
        left -= right - (src_w - 1.0)
        right = float(src_w - 1)
    if bottom > src_h - 1.0:
        top -= bottom - (src_h - 1.0)
        bottom = float(src_h - 1)

    ix1 = max(0, int(round(left)))
    iy1 = max(0, int(round(top)))
    ix2 = min(src_w, max(ix1 + 1, int(round(right)) + 1))
    iy2 = min(src_h, max(iy1 + 1, int(round(bottom)) + 1))
    patch = frame_bgr[iy1:iy2, ix1:ix2]
    if patch.size == 0:
        return np.zeros((out_h, out_w, 3), dtype=np.uint8)
    return cv2.resize(patch, (out_w, out_h), interpolation=cv2.INTER_LINEAR)


def _nms_boxes(boxes: np.ndarray, scores: np.ndarray, iou_thresh: float = 0.4) -> list[int]:
    if boxes.size == 0:
        return []
    x1 = boxes[:, 0]
    y1 = boxes[:, 1]
    x2 = boxes[:, 2]
    y2 = boxes[:, 3]
    areas = np.maximum(0.0, x2 - x1 + 1.0) * np.maximum(0.0, y2 - y1 + 1.0)
    order = scores.argsort()[::-1]
    keep: list[int] = []
    while order.size > 0:
        i = int(order[0])
        keep.append(i)
        if order.size == 1:
            break
        xx1 = np.maximum(x1[i], x1[order[1:]])
        yy1 = np.maximum(y1[i], y1[order[1:]])
        xx2 = np.minimum(x2[i], x2[order[1:]])
        yy2 = np.minimum(y2[i], y2[order[1:]])
        inter = np.maximum(0.0, xx2 - xx1 + 1.0) * np.maximum(0.0, yy2 - yy1 + 1.0)
        iou = inter / np.maximum(1e-6, areas[i] + areas[order[1:]] - inter)
        inds = np.where(iou <= iou_thresh)[0]
        order = order[inds + 1]
    return keep


class SCRFDDetector:
    def __init__(self, model_path: str | None = None):
        self.model_path = model_path or get_resource_path("optimized_models", "face_id", "det_500m.onnx")
        self.session = None
        self.input_name = ""
        self._anchor_cache: dict[tuple[int, int, int], np.ndarray] = {}
        self._lock = threading.RLock()

    def ensure_loaded(self) -> bool:
        with self._lock:
            if self.session is not None:
                return True
            if not os.path.isfile(self.model_path):
                logger.warning("[FaceID] SCRFD model not found: %s", self.model_path)
                return False
            try:
                self.session, ep = create_onnx_session(self.model_path, prefer_gpu=True)
                self.input_name = self.session.get_inputs()[0].name
                logger.info("[FaceID] SCRFD detector loaded (%s)", ep)
                return True
            except Exception as exc:
                logger.error("[FaceID] SCRFD init error: %s", exc)
                self.session = None
                return False

    def _get_anchor_centers(self, feat_h: int, feat_w: int, stride: int) -> np.ndarray:
        key = (feat_h, feat_w, stride)
        cached = self._anchor_cache.get(key)
        if cached is not None:
            return cached
        grid_y, grid_x = np.mgrid[:feat_h, :feat_w]
        centers = np.stack((grid_x, grid_y), axis=-1).astype(np.float32) * float(stride)
        centers = centers.reshape(-1, 2)
        if SCRFD_NUM_ANCHORS > 1:
            centers = np.repeat(centers, SCRFD_NUM_ANCHORS, axis=0)
        self._anchor_cache[key] = centers
        return centers

    def detect(
        self,
        frame_bgr: np.ndarray,
        input_size: tuple[int, int] = (320, 320),
        score_thresh: float = 0.50,
        nms_thresh: float = 0.40,
    ) -> list[DetectedFace]:
        if frame_bgr is None or frame_bgr.size == 0:
            return []
        if not self.ensure_loaded():
            return []

        src_h, src_w = frame_bgr.shape[:2]
        in_w, in_h = int(input_size[0]), int(input_size[1])
        im_ratio = float(src_h) / max(1.0, float(src_w))
        model_ratio = float(in_h) / max(1.0, float(in_w))
        if im_ratio > model_ratio:
            new_h = in_h
            new_w = max(1, int(round(new_h / im_ratio)))
        else:
            new_w = in_w
            new_h = max(1, int(round(new_w * im_ratio)))
        det_scale = float(new_h) / max(1.0, float(src_h))

        resized = cv2.resize(frame_bgr, (new_w, new_h), interpolation=cv2.INTER_LINEAR)
        canvas = np.zeros((in_h, in_w, 3), dtype=np.uint8)
        canvas[:new_h, :new_w, :] = resized

        blob = cv2.dnn.blobFromImage(
            canvas,
            scalefactor=1.0 / 128.0,
            size=(in_w, in_h),
            mean=(127.5, 127.5, 127.5),
            swapRB=True,
        )

        with self._lock:
            outputs = self.session.run(None, {self.input_name: blob})

        fmc = len(SCRFD_STRIDES)
        if len(outputs) < fmc * 3:
            return []

        scores_list: list[np.ndarray] = []
        bboxes_list: list[np.ndarray] = []
        kpss_list: list[np.ndarray] = []

        for idx, stride in enumerate(SCRFD_STRIDES):
            scores = outputs[idx].reshape(-1)
            bbox_preds = outputs[idx + fmc].reshape(-1, 4) * float(stride)
            kps_preds = outputs[idx + fmc * 2].reshape(-1, 10) * float(stride)

            feat_h = int(in_h / stride)
            feat_w = int(in_w / stride)
            centers = self._get_anchor_centers(feat_h, feat_w, stride)
            if centers.shape[0] != scores.shape[0]:
                continue

            pos_inds = np.where(scores >= score_thresh)[0]
            if pos_inds.size == 0:
                continue

            pos_scores = scores[pos_inds]
            pos_centers = centers[pos_inds]
            pos_bbox = bbox_preds[pos_inds]
            pos_kps = kps_preds[pos_inds]

            x1 = pos_centers[:, 0] - pos_bbox[:, 0]
            y1 = pos_centers[:, 1] - pos_bbox[:, 1]
            x2 = pos_centers[:, 0] + pos_bbox[:, 2]
            y2 = pos_centers[:, 1] + pos_bbox[:, 3]
            decoded_boxes = np.stack((x1, y1, x2, y2), axis=-1)

            decoded_kps = np.empty((pos_inds.size, 5, 2), dtype=np.float32)
            for k in range(5):
                decoded_kps[:, k, 0] = pos_centers[:, 0] + pos_kps[:, k * 2]
                decoded_kps[:, k, 1] = pos_centers[:, 1] + pos_kps[:, k * 2 + 1]

            scores_list.append(pos_scores)
            bboxes_list.append(decoded_boxes)
            kpss_list.append(decoded_kps)

        if not scores_list:
            return []

        all_scores = np.concatenate(scores_list, axis=0)
        all_boxes = np.concatenate(bboxes_list, axis=0) / det_scale
        all_kps = np.concatenate(kpss_list, axis=0) / det_scale

        all_boxes[:, 0] = np.clip(all_boxes[:, 0], 0.0, float(src_w))
        all_boxes[:, 1] = np.clip(all_boxes[:, 1], 0.0, float(src_h))
        all_boxes[:, 2] = np.clip(all_boxes[:, 2], 0.0, float(src_w))
        all_boxes[:, 3] = np.clip(all_boxes[:, 3], 0.0, float(src_h))

        keep = _nms_boxes(all_boxes, all_scores, iou_thresh=nms_thresh)
        results: list[DetectedFace] = []
        for k_idx in keep:
            bx1, by1, bx2, by2 = [float(v) for v in all_boxes[k_idx]]
            if (bx2 - bx1) < MIN_FACE_PIXEL_SIZE or (by2 - by1) < MIN_FACE_PIXEL_SIZE:
                continue
            kps = all_kps[k_idx].copy()
            yaw, pitch = estimate_head_pose(kps)
            sharpness = compute_face_sharpness(frame_bgr, (bx1, by1, bx2, by2))
            results.append(
                DetectedFace(
                    bbox=(bx1, by1, bx2, by2),
                    score=float(all_scores[k_idx]),
                    landmarks=kps,
                    yaw=yaw,
                    pitch=pitch,
                    sharpness=sharpness,
                )
            )

        results.sort(
            key=lambda f: (f.bbox[2] - f.bbox[0]) * (f.bbox[3] - f.bbox[1]),
            reverse=True,
        )
        return results


class ArcFaceEmbedder:
    def __init__(self, model_path: str | None = None):
        self.model_path = model_path or get_resource_path("optimized_models", "face_id", "w600k_mbf.onnx")
        self.session = None
        self.input_name = ""
        self._lock = threading.RLock()

    def ensure_loaded(self) -> bool:
        with self._lock:
            if self.session is not None:
                return True
            if not os.path.isfile(self.model_path):
                logger.warning("[FaceID] ArcFace model not found: %s", self.model_path)
                return False
            try:
                self.session, ep = create_onnx_session(self.model_path, prefer_gpu=True)
                self.input_name = self.session.get_inputs()[0].name
                logger.info("[FaceID] ArcFace embedder loaded (%s)", ep)
                return True
            except Exception as exc:
                logger.error("[FaceID] ArcFace init error: %s", exc)
                self.session = None
                return False

    def extract(self, frame_bgr: np.ndarray, landmarks: np.ndarray) -> np.ndarray | None:
        if not self.ensure_loaded():
            return None
        aligned = align_face_arcface(frame_bgr, landmarks)
        blob = cv2.dnn.blobFromImage(
            aligned,
            scalefactor=1.0 / 127.5,
            size=(112, 112),
            mean=(127.5, 127.5, 127.5),
            swapRB=True,
        )
        with self._lock:
            raw_out = self.session.run(None, {self.input_name: blob})[0]
        return _l2_normalize(raw_out[0])


class MiniFASNetAntiSpoof:
    def __init__(self, model_path: str | None = None):
        self.model_path = model_path or get_resource_path("optimized_models", "face_id", "minifasnet_v2.onnx")
        self.session = None
        self.input_name = ""
        self._lock = threading.RLock()

    def ensure_loaded(self) -> bool:
        with self._lock:
            if self.session is not None:
                return True
            if not os.path.isfile(self.model_path):
                logger.warning("[FaceID] Anti-spoof model not found: %s", self.model_path)
                return False
            try:
                self.session, ep = create_onnx_session(self.model_path, prefer_gpu=True)
                self.input_name = self.session.get_inputs()[0].name
                logger.info("[FaceID] MiniFASNetV2 anti-spoofing loaded (%s)", ep)
                return True
            except Exception as exc:
                logger.error("[FaceID] MiniFASNetV2 init error: %s", exc)
                self.session = None
                return False

    def check_liveness(
        self,
        frame_bgr: np.ndarray,
        bbox: tuple[float, float, float, float],
        threshold: float = LIVENESS_REAL_THRESHOLD,
    ) -> tuple[bool, float, int]:
        if not self.ensure_loaded():
            return True, 1.0, 1
        patch = crop_liveness_patch(frame_bgr, bbox, scale=2.7, out_w=80, out_h=80)
        tensor = np.transpose(patch, (2, 0, 1)).astype(np.float32)[np.newaxis, ...]
        with self._lock:
            logits = self.session.run(None, {self.input_name: tensor})[0][0]
        probs = _softmax(logits)
        label = int(np.argmax(probs))
        real_prob = float(probs[1]) if probs.size > 1 else 0.0
        is_real = (label == 1) and (real_prob >= float(threshold))
        return is_real, real_prob, label


class FaceIDEngine:
    def __init__(
        self,
        owner_dir: str | None = None,
        detector: SCRFDDetector | None = None,
        embedder: ArcFaceEmbedder | None = None,
        antispoof: MiniFASNetAntiSpoof | None = None,
    ):
        self._lock = threading.RLock()
        self.owner_dir = owner_dir or self._resolve_owner_dir()
        self.profile_path = os.path.join(self.owner_dir, "face_id_profile.npz")
        self.meta_path = os.path.join(self.owner_dir, "face_id_meta.json")

        self.detector = detector or SCRFDDetector()
        self.embedder = embedder or ArcFaceEmbedder()
        self.antispoof = antispoof or MiniFASNetAntiSpoof()

        self.anchor_embeddings: np.ndarray = np.zeros((0, 512), dtype=np.float32)
        self.adaptive_embeddings: np.ndarray = np.zeros((0, 512), dtype=np.float32)
        self.meta: dict[str, Any] = {
            "version": 2,
            "created_at": 0.0,
            "updated_at": 0.0,
            "poses": [],
            "has_alt_appearance": False,
            "imported_photos": [],
        }
        self._last_adaptive_save_ts = 0.0

    @staticmethod
    def _resolve_owner_dir() -> str:
        owner_folder = os.path.normpath(get_user_data_path("owner_face"))
        if IS_WINDOWS:
            legacy_folder = get_default_user_data_dir("owner_face")
            has_primary = os.path.exists(owner_folder) and any(
                os.listdir(owner_folder)
            )
            if not has_primary and os.path.exists(legacy_folder):
                return legacy_folder
        return owner_folder

    def has_profile(self) -> bool:
        with self._lock:
            return self.anchor_embeddings.shape[0] > 0

    def get_profile_stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "enrolled": self.anchor_embeddings.shape[0] > 0,
                "anchor_count": int(self.anchor_embeddings.shape[0]),
                "adaptive_count": int(self.adaptive_embeddings.shape[0]),
                "total_count": int(self.anchor_embeddings.shape[0] + self.adaptive_embeddings.shape[0]),
                "poses": list(self.meta.get("poses", [])),
                "has_alt_appearance": bool(self.meta.get("has_alt_appearance", False)),
                "updated_at": float(self.meta.get("updated_at", 0.0)),
            }

    def load_profile(self, sync_legacy_photos: bool = True) -> bool:
        with self._lock:
            self.anchor_embeddings = np.zeros((0, 512), dtype=np.float32)
            self.adaptive_embeddings = np.zeros((0, 512), dtype=np.float32)
            self.meta = {
                "version": 2,
                "created_at": 0.0,
                "updated_at": 0.0,
                "poses": [],
                "has_alt_appearance": False,
                "imported_photos": [],
            }

            if os.path.isfile(self.meta_path):
                try:
                    with open(self.meta_path, "r", encoding="utf-8") as f:
                        loaded_meta = json.load(f)
                    if isinstance(loaded_meta, dict):
                        self.meta.update(loaded_meta)
                except Exception as exc:
                    logger.warning("[FaceID] Failed to read profile meta: %s", exc)

            if os.path.isfile(self.profile_path):
                try:
                    with np.load(self.profile_path, allow_pickle=False) as data:
                        if "anchors" in data:
                            anc = np.asarray(data["anchors"], dtype=np.float32)
                            if anc.ndim == 2 and anc.shape[1] == 512:
                                self.anchor_embeddings = anc
                        if "adaptive" in data:
                            adp = np.asarray(data["adaptive"], dtype=np.float32)
                            if adp.ndim == 2 and adp.shape[1] == 512:
                                self.adaptive_embeddings = adp
                except Exception as exc:
                    logger.warning("[FaceID] Failed to load profile npz: %s", exc)

            if sync_legacy_photos and os.path.isdir(self.owner_dir):
                self._sync_legacy_photos_locked()

            return self.anchor_embeddings.shape[0] > 0

    def _save_profile_locked(self) -> None:
        os.makedirs(self.owner_dir, exist_ok=True)
        now_ts = time.time()
        if not self.meta.get("created_at"):
            self.meta["created_at"] = now_ts
        self.meta["updated_at"] = now_ts

        tmp_npz = os.path.join(self.owner_dir, "face_id_profile.tmp.npz")
        np.savez(
            tmp_npz,
            anchors=self.anchor_embeddings.astype(np.float32, copy=False),
            adaptive=self.adaptive_embeddings.astype(np.float32, copy=False),
        )
        os.replace(tmp_npz, self.profile_path)

        tmp_meta = os.path.join(self.owner_dir, "face_id_meta.json.tmp")
        with open(tmp_meta, "w", encoding="utf-8") as f:
            json.dump(self.meta, f, ensure_ascii=False, indent=2)
        os.replace(tmp_meta, self.meta_path)

    def _sync_legacy_photos_locked(self) -> int:
        valid_exts = (".jpg", ".jpeg", ".png", ".webp", ".bmp")
        already = set(self.meta.get("imported_photos", []))
        photo_files = [
            f for f in sorted(os.listdir(self.owner_dir))
            if f.lower().endswith(valid_exts) and f not in already
        ]
        if not photo_files:
            return 0
        added = 0
        for fname in photo_files:
            fpath = os.path.join(self.owner_dir, fname)
            emb = self.extract_embedding_from_image_file(fpath)
            if emb is not None:
                self._append_anchor_locked(emb)
                already.add(fname)
                added += 1
        if added > 0:
            self.meta["imported_photos"] = sorted(already)
            self._save_profile_locked()
            logger.info("[FaceID] Migrated %d owner face photos to ONNX ArcFace profile", added)
        return added

    def _append_anchor_locked(self, emb: np.ndarray) -> None:
        normed = _l2_normalize(emb).reshape(1, 512)
        if self.anchor_embeddings.shape[0] == 0:
            self.anchor_embeddings = normed
        else:
            self.anchor_embeddings = np.vstack([self.anchor_embeddings, normed])
            if self.anchor_embeddings.shape[0] > MAX_ANCHOR_EMBEDDINGS:
                self.anchor_embeddings = self.anchor_embeddings[-MAX_ANCHOR_EMBEDDINGS:]

    def save_enrollment(
        self,
        embeddings: list[np.ndarray],
        poses: list[str] | None = None,
        append_alt_appearance: bool = False,
    ) -> int:
        valid = [_l2_normalize(e).reshape(1, 512) for e in embeddings if np.asarray(e).size == 512]
        if not valid:
            return 0
        with self._lock:
            stacked = np.vstack(valid).astype(np.float32, copy=False)
            if append_alt_appearance and self.anchor_embeddings.shape[0] > 0:
                combined = np.vstack([self.anchor_embeddings, stacked])
                if combined.shape[0] > MAX_ANCHOR_EMBEDDINGS:
                    combined = combined[-MAX_ANCHOR_EMBEDDINGS:]
                self.anchor_embeddings = combined
                self.meta["has_alt_appearance"] = True
            else:
                self.anchor_embeddings = stacked[:MAX_ANCHOR_EMBEDDINGS]
                self.adaptive_embeddings = np.zeros((0, 512), dtype=np.float32)
                self.meta["has_alt_appearance"] = False
            if poses:
                existing_poses = set(self.meta.get("poses", [])) if append_alt_appearance else set()
                self.meta["poses"] = sorted(existing_poses.union(poses))
            self._save_profile_locked()
            return int(self.anchor_embeddings.shape[0])

    def reset_profile(self, remove_legacy_photos: bool = False) -> None:
        with self._lock:
            self.anchor_embeddings = np.zeros((0, 512), dtype=np.float32)
            self.adaptive_embeddings = np.zeros((0, 512), dtype=np.float32)
            self.meta = {
                "version": 2,
                "created_at": 0.0,
                "updated_at": 0.0,
                "poses": [],
                "has_alt_appearance": False,
                "imported_photos": [],
            }
            for path in (
                self.profile_path,
                self.meta_path,
                os.path.join(self.owner_dir, "encodings_cache.npy"),
            ):
                if os.path.isfile(path):
                    try:
                        os.remove(path)
                    except OSError as exc:
                        logger.debug("[FaceID] Failed to remove %s: %s", path, exc)
            if remove_legacy_photos and os.path.isdir(self.owner_dir):
                valid_exts = (".jpg", ".jpeg", ".png", ".webp", ".bmp")
                for fname in os.listdir(self.owner_dir):
                    if fname.lower().endswith(valid_exts):
                        try:
                            os.remove(os.path.join(self.owner_dir, fname))
                        except OSError:
                            pass

    def import_photo_files(self, file_paths: list[str]) -> int:
        added = 0
        with self._lock:
            for path in file_paths:
                emb = self.extract_embedding_from_image_file(path)
                if emb is not None:
                    self._append_anchor_locked(emb)
                    added += 1
            if added > 0:
                self._save_profile_locked()
        return added

    def extract_embedding_from_image_file(self, file_path: str) -> np.ndarray | None:
        if not file_path or not os.path.isfile(file_path):
            return None
        try:
            raw_bytes = np.fromfile(file_path, dtype=np.uint8)
            frame_bgr = cv2.imdecode(raw_bytes, cv2.IMREAD_COLOR)
        except Exception as exc:
            logger.debug("[FaceID] Could not decode image %s: %s", file_path, exc)
            return None
        if frame_bgr is None or frame_bgr.size == 0:
            return None
        faces = self.detector.detect(frame_bgr, input_size=(320, 320), score_thresh=0.45)
        if not faces:
            faces = self.detector.detect(frame_bgr, input_size=(640, 640), score_thresh=0.40)
        if not faces:
            return None
        return self.embedder.extract(frame_bgr, faces[0].landmarks)

    def analyze_frame_for_enrollment(self, frame_bgr: np.ndarray) -> tuple[DetectedFace | None, bool, float, np.ndarray | None]:
        faces = self.detector.detect(frame_bgr, input_size=(320, 320), score_thresh=0.55)
        if not faces:
            return None, False, 0.0, None
        face = faces[0]
        is_live, live_prob, _ = self.antispoof.check_liveness(frame_bgr, face.bbox)
        emb = self.embedder.extract(frame_bgr, face.landmarks) if is_live else None
        return face, is_live, live_prob, emb

    def match_embedding(
        self,
        emb: np.ndarray,
        threshold: float = DEFAULT_MATCH_THRESHOLD,
    ) -> tuple[bool, float, float]:
        normed = _l2_normalize(emb)
        with self._lock:
            if self.anchor_embeddings.shape[0] == 0:
                return True, 1.0, 1.0
            anchor_sims = self.anchor_embeddings @ normed
            best_anchor = float(np.max(anchor_sims))
            best_overall = best_anchor
            if self.adaptive_embeddings.shape[0] > 0:
                adaptive_sims = self.adaptive_embeddings @ normed
                best_overall = max(best_overall, float(np.max(adaptive_sims)))
        return best_overall >= float(threshold), best_overall, best_anchor

    def _maybe_update_adaptive_locked(
        self,
        emb: np.ndarray,
        best_overall: float,
        best_anchor: float,
        sharpness: float,
        is_live: bool,
    ) -> bool:
        if not is_live or sharpness < ADAPTIVE_MIN_SHARPNESS:
            return False
        if best_anchor < ADAPTIVE_ANCHOR_MIN_SIM or best_overall >= ADAPTIVE_NOVELTY_MAX_SIM:
            return False
        now_m = time.monotonic()
        if (now_m - self._last_adaptive_save_ts) < ADAPTIVE_COOLDOWN_SEC:
            return False
        self._last_adaptive_save_ts = now_m
        normed = _l2_normalize(emb).reshape(1, 512)
        if self.adaptive_embeddings.shape[0] == 0:
            self.adaptive_embeddings = normed
        else:
            self.adaptive_embeddings = np.vstack([self.adaptive_embeddings, normed])
            if self.adaptive_embeddings.shape[0] > MAX_ADAPTIVE_EMBEDDINGS:
                self.adaptive_embeddings = self.adaptive_embeddings[-MAX_ADAPTIVE_EMBEDDINGS:]
        try:
            self._save_profile_locked()
            logger.info(
                "[FaceID] Adaptive template saved (sim=%.3f, anchor=%.3f, total_adaptive=%d)",
                best_overall,
                best_anchor,
                self.adaptive_embeddings.shape[0],
            )
            return True
        except Exception as exc:
            logger.debug("[FaceID] Adaptive save skipped: %s", exc)
            return False

    def verify_frame(
        self,
        frame_bgr: np.ndarray,
        enable_antispoof: bool = True,
        enable_adaptive: bool = True,
        match_threshold: float = DEFAULT_MATCH_THRESHOLD,
    ) -> FaceVerificationResult:
        faces = self.detector.detect(frame_bgr, input_size=(320, 320), score_thresh=0.50)
        if not faces:
            return FaceVerificationResult(face_detected=False, is_owner=False)

        if not self.has_profile():
            return FaceVerificationResult(
                face_detected=True,
                is_owner=True,
                is_live=True,
                similarity=1.0,
                liveness_score=1.0,
                face=faces[0],
            )

        best_non_owner: FaceVerificationResult | None = None
        for face in faces:
            is_live = True
            live_prob = 1.0
            if enable_antispoof:
                is_live, live_prob, _ = self.antispoof.check_liveness(frame_bgr, face.bbox)

            emb = self.embedder.extract(frame_bgr, face.landmarks)
            if emb is None:
                continue

            matched, best_sim, best_anchor = self.match_embedding(emb, threshold=match_threshold)
            if matched and is_live:
                updated = False
                if enable_adaptive:
                    with self._lock:
                        updated = self._maybe_update_adaptive_locked(
                            emb=emb,
                            best_overall=best_sim,
                            best_anchor=best_anchor,
                            sharpness=face.sharpness,
                            is_live=is_live,
                        )
                return FaceVerificationResult(
                    face_detected=True,
                    is_owner=True,
                    is_live=True,
                    similarity=best_sim,
                    liveness_score=live_prob,
                    spoof_detected=False,
                    adaptive_updated=updated,
                    face=face,
                )

            candidate = FaceVerificationResult(
                face_detected=True,
                is_owner=False,
                is_live=is_live,
                similarity=best_sim,
                liveness_score=live_prob,
                spoof_detected=(matched and not is_live),
                face=face,
            )
            if best_non_owner is None or candidate.similarity > best_non_owner.similarity:
                best_non_owner = candidate

        if best_non_owner is not None:
            return best_non_owner
        return FaceVerificationResult(face_detected=True, is_owner=False, face=faces[0])


_shared_engine_lock = threading.RLock()
_shared_engine: FaceIDEngine | None = None


def get_face_id_engine(reload_profile: bool = False) -> FaceIDEngine:
    global _shared_engine
    with _shared_engine_lock:
        if _shared_engine is None:
            _shared_engine = FaceIDEngine()
            _shared_engine.load_profile(sync_legacy_photos=True)
        elif reload_profile:
            _shared_engine.load_profile(sync_legacy_photos=True)
        return _shared_engine
