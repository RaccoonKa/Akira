import ast
import io
import os
import sys
import tempfile
import tokenize
import unittest
from pathlib import Path
from unittest.mock import MagicMock

import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


class TestFaceIDOnnxSystem(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PyQt6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def test_01_zero_comments_b006_and_no_dlib_in_face_id_modules(self):
        files = (
            Path("core/vision/face_id_engine.py"),
            Path("core/vision/presence_manager.py"),
            Path("gui/dialogs/face_manager_dialog.py"),
            Path("tests/test_face_id_onnx.py"),
        )
        forbidden_marker = "TO" + "DO"
        forbidden_fr = "face_" + "recognition"
        forbidden_dlib = "import " + "dlib"
        for path in files:
            src = path.read_text(encoding="utf-8")
            self.assertNotIn(forbidden_fr, src, str(path))
            self.assertNotIn(forbidden_dlib, src, str(path))
            tree = ast.parse(src, filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    for default in list(node.args.defaults) + [
                        d for d in node.args.kw_defaults if d is not None
                    ]:
                        self.assertNotIsInstance(default, (ast.List, ast.Dict, ast.Set), f"{path}:{node.lineno}")
            for tok in tokenize.generate_tokens(io.StringIO(src).readline):
                self.assertNotEqual(tok.type, tokenize.COMMENT, f"Comment in {path}:{tok.start[0]}")
                if tok.type == tokenize.STRING:
                    self.assertNotIn(forbidden_marker, tok.string, f"Marker in {path}:{tok.start[0]}")

    def test_02_real_onnx_models_load_and_run_inference(self):
        from core.vision.face_id_engine import (
            ArcFaceEmbedder,
            MiniFASNetAntiSpoof,
            SCRFDDetector,
            classify_pose_sector,
            estimate_head_pose,
        )

        det = SCRFDDetector()
        emb_net = ArcFaceEmbedder()
        spoof_net = MiniFASNetAntiSpoof()

        if os.path.isfile(det.model_path):
            self.assertTrue(det.ensure_loaded())
            blank = np.zeros((240, 320, 3), dtype=np.uint8)
            self.assertEqual(det.detect(blank), [])

        if os.path.isfile(emb_net.model_path):
            self.assertTrue(emb_net.ensure_loaded())
            sample = np.full((240, 320, 3), 120, dtype=np.uint8)
            kps = np.array(
                [[120, 95], [200, 95], [160, 130], [130, 170], [190, 170]],
                dtype=np.float32,
            )
            vec = emb_net.extract(sample, kps)
            self.assertIsNotNone(vec)
            self.assertEqual(vec.shape, (512,))
            self.assertAlmostEqual(float(np.linalg.norm(vec)), 1.0, places=3)

        if os.path.isfile(spoof_net.model_path):
            self.assertTrue(spoof_net.ensure_loaded())
            blank = np.zeros((240, 320, 3), dtype=np.uint8)
            is_real, prob, label = spoof_net.check_liveness(blank, (80, 40, 240, 200))
            self.assertIsInstance(is_real, bool)
            self.assertGreaterEqual(prob, 0.0)
            self.assertLessEqual(prob, 1.0)
            self.assertIn(label, (0, 1, 2))

        center_kps = np.array([[100, 100], [200, 100], [150, 152], [115, 200], [185, 200]], dtype=np.float32)
        left_kps = np.array([[100, 100], [200, 100], [125, 152], [115, 200], [185, 200]], dtype=np.float32)
        right_kps = np.array([[100, 100], [200, 100], [175, 152], [115, 200], [185, 200]], dtype=np.float32)
        up_kps = np.array([[100, 100], [200, 100], [150, 128], [115, 200], [185, 200]], dtype=np.float32)
        down_kps = np.array([[100, 100], [200, 100], [150, 176], [115, 200], [185, 200]], dtype=np.float32)

        self.assertEqual(classify_pose_sector(*estimate_head_pose(center_kps)), "center")
        self.assertEqual(classify_pose_sector(*estimate_head_pose(left_kps)), "left")
        self.assertEqual(classify_pose_sector(*estimate_head_pose(right_kps)), "right")
        self.assertEqual(classify_pose_sector(*estimate_head_pose(up_kps)), "up")
        self.assertEqual(classify_pose_sector(*estimate_head_pose(down_kps)), "down")

    def test_03_adaptive_gallery_antispoof_rejection_and_persistence(self):
        from core.vision.face_id_engine import DetectedFace, FaceIDEngine
        from core.vision.presence_manager import PresenceManager

        rng = np.random.RandomState(7)
        owner_base = rng.randn(512).astype(np.float32)
        owner_base /= np.linalg.norm(owner_base)

        owner_headphones = owner_base * 0.68 + rng.randn(512).astype(np.float32) * 0.03
        owner_headphones /= np.linalg.norm(owner_headphones)

        stranger = rng.randn(512).astype(np.float32)
        stranger /= np.linalg.norm(stranger)

        fake_face = DetectedFace(
            bbox=(100.0, 80.0, 260.0, 240.0),
            score=0.95,
            landmarks=np.zeros((5, 2), dtype=np.float32),
            sharpness=85.0,
        )

        with tempfile.TemporaryDirectory(prefix="akira_faceid_") as tmp:
            det = MagicMock()
            det.detect.return_value = [fake_face]
            emb = MagicMock()
            spoof = MagicMock()

            engine = FaceIDEngine(owner_dir=tmp, detector=det, embedder=emb, antispoof=spoof)
            saved = engine.save_enrollment([owner_base], poses=["center", "left", "right"])
            self.assertEqual(saved, 1)

            emb.extract.return_value = owner_headphones
            spoof.check_liveness.return_value = (True, 0.94, 1)
            res_ok = engine.verify_frame(np.zeros((320, 320, 3), dtype=np.uint8))
            self.assertTrue(res_ok.face_detected)
            self.assertTrue(res_ok.is_owner)
            self.assertTrue(res_ok.is_live)
            self.assertTrue(res_ok.adaptive_updated)
            self.assertEqual(engine.get_profile_stats()["adaptive_count"], 1)

            spoof.check_liveness.return_value = (False, 0.11, 2)
            res_spoof = engine.verify_frame(np.zeros((320, 320, 3), dtype=np.uint8))
            self.assertTrue(res_spoof.face_detected)
            self.assertFalse(res_spoof.is_owner)
            self.assertTrue(res_spoof.spoof_detected)

            pm = PresenceManager(timeout_seconds=60, engine=engine)
            spoof_hits = []
            pm.spoof_detected.connect(lambda: spoof_hits.append(True))
            f1, o1 = pm.verify_faces_bgr(np.zeros((320, 320, 3), dtype=np.uint8))
            self.assertTrue(f1)
            self.assertTrue(o1)
            f2, o2 = pm.verify_faces_bgr(np.zeros((320, 320, 3), dtype=np.uint8))
            self.assertTrue(f2)
            self.assertFalse(o2)
            self.assertEqual(len(spoof_hits), 1)

            emb.extract.return_value = stranger
            spoof.check_liveness.return_value = (True, 0.92, 1)
            res_stranger = engine.verify_frame(np.zeros((320, 320, 3), dtype=np.uint8))
            self.assertTrue(res_stranger.face_detected)
            self.assertFalse(res_stranger.is_owner)
            self.assertFalse(res_stranger.spoof_detected)

            reloaded = FaceIDEngine(owner_dir=tmp, detector=det, embedder=emb, antispoof=spoof)
            self.assertTrue(reloaded.load_profile(sync_legacy_photos=False))
            self.assertEqual(reloaded.get_profile_stats()["anchor_count"], 1)
            self.assertEqual(reloaded.get_profile_stats()["adaptive_count"], 1)

    def test_04_interactive_face_manager_dialog_renders_in_both_themes(self):
        from PyQt6.QtGui import QImage, QPixmap
        from gui.dialogs.face_manager_dialog import FaceManagerDialog

        for theme in ("dark", "light"):
            dlg = FaceManagerDialog(theme=theme)
            try:
                dlg.show()
                self.app.processEvents()
                self.assertFalse(dlg._is_scanning)
                self.assertIsNotNone(dlg.scanner_orb)
                self.assertIsNotNone(dlg.btn_start_scan)
                self.assertIsNotNone(dlg.btn_alt_appearance)
                self.assertFalse(hasattr(dlg, "btn_import_photo"))

                fake_img = QImage(320, 240, QImage.Format.Format_RGB888)
                fake_img.fill(40)
                dlg.scanner_orb.update_scan_frame(
                    fake_img,
                    {
                        "state": "capturing",
                        "progress": 0.6,
                        "active_sector": "left",
                        "sector_counts": {"center": 2, "left": 1, "right": 0, "up": 0, "down": 0},
                    },
                )
                pm = QPixmap(dlg.size())
                dlg.render(pm)
                self.assertFalse(pm.isNull())
            finally:
                dlg.close()
                dlg.deleteLater()
                self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
