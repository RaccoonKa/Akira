import os
import json
import numpy as np
import onnxruntime as ort
from core.logger import get_logger
from core.nlp.fast_tokenizer import load_fast_tokenizer
from core.utils.config import get_resource_path
from core.utils.onnx_runtime import create_onnx_session

logger = get_logger("joint_nlu")


class JointNLU:
    def __init__(self, model_dir="optimized_models/joint_nlu"):
        full_model_dir = get_resource_path("optimized_models", "joint_nlu")

        config_path = os.path.join(full_model_dir, "nlu_config.json")
        with open(config_path, "r", encoding="utf-8") as f:
            cfg = json.load(f)
            self.id2intent = {int(k): v for k, v in cfg["id2intent"].items()}
            self.id2slot = {int(k): v for k, v in cfg["id2slot"].items()}

        self.tokenizer = load_fast_tokenizer(full_model_dir)

        onnx_model_path = os.path.join(full_model_dir, "model_quant.onnx")
        self.session = None
        if os.path.isfile(onnx_model_path) and os.path.getsize(onnx_model_path) > 1024:
            try:
                self.session, _ = create_onnx_session(onnx_model_path, ort_module=ort, prefer_gpu=True)
            except Exception as e:
                logger.warning("[JointNLU] ONNX session init failed, using fallback: %s", e)
                self.session = None

    def predict(self, text):
        if not text:
            return None, 0.0, {}

        text_low = text.lower()
        inputs = self.tokenizer(text_low, return_offsets_mapping=True, return_tensors="np")
        if self.session is None:
            fallback_intent = self.id2intent.get(0, "unknown")
            return fallback_intent, 0.0, {}
        offset_mapping = inputs["offset_mapping"][0].tolist()

        ort_inputs = {
            "input_ids": inputs["input_ids"].astype(np.int64),
            "attention_mask": inputs["attention_mask"].astype(np.int64)
        }

        intent_logits, slot_logits = self.session.run(None, ort_inputs)

        exp_logits = np.exp(intent_logits[0] - np.max(intent_logits[0]))
        intent_probs = exp_logits / exp_logits.sum()

        predicted_idx = int(np.argmax(intent_probs))
        confidence_val = float(intent_probs[predicted_idx])
        intent_name = self.id2intent.get(predicted_idx, None)

        slot_preds = np.argmax(slot_logits[0], axis=-1)

        slots = {}
        current_entity = None
        current_start = None
        current_end = None

        for pred, (start, end) in zip(slot_preds, offset_mapping):
            if start == end:
                continue

            label = self.id2slot.get(int(pred), "O")

            if label.startswith("B-"):
                if current_entity and current_start is not None and current_end is not None:
                    slots[current_entity] = text_low[current_start:current_end].strip()
                current_entity = label[2:]
                current_start = start
                current_end = end
            elif label.startswith("I-") and current_entity == label[2:]:
                current_end = end
            else:
                if current_entity and current_start is not None and current_end is not None:
                    slots[current_entity] = text_low[current_start:current_end].strip()
                    current_entity = None
                    current_start = None
                    current_end = None

        if current_entity and current_start is not None and current_end is not None:
            slots[current_entity] = text_low[current_start:current_end].strip()

        return intent_name, confidence_val, slots