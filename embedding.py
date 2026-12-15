# -*- coding: utf-8 -*-
"""memory-core 向量检索：embeddinggemma-300m-ONNX 量化模型（中文专用），L2 归一化余弦"""
import os
import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer

MODEL_DIR = os.environ.get("EMBEDDING_MODEL_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "models", "embeddinggemma-300m"))

_session = None
_tokenizer = None
_input_names = None
_output_names = None


def _load():
    global _session, _tokenizer, _input_names, _output_names
    if _session is None:
        _tokenizer = Tokenizer.from_file(os.path.join(MODEL_DIR, "tokenizer.json"))
        _session = ort.InferenceSession(os.path.join(MODEL_DIR, "onnx", "model_quantized.onnx"), providers=["CPUExecutionProvider"])
        _input_names = [i.name for i in _session.get_inputs()]
        _output_names = [o.name for o in _session.get_outputs()]


def embed(texts, prefix="passage"):
    """texts: list[str] -> np.ndarray (n, dim) L2 归一化"""
    _load()
    full = [f"{prefix}: {t}" for t in texts]
    enc = _tokenizer.encode_batch(full)
    max_len = max(len(e.ids) for e in enc)
    input_ids = np.zeros((len(enc), max_len), dtype=np.int64)
    attention_mask = np.zeros((len(enc), max_len), dtype=np.int64)
    for i, e in enumerate(enc):
        L = len(e.ids)
        input_ids[i, :L] = e.ids
        attention_mask[i, :L] = e.attention_mask
    feed = {}
    # 匹配 onnx 输入名（常见 input_ids / attention_mask）
    names = {n.lower(): n for n in _input_names}
    feed[names.get("input_ids", _input_names[0])] = input_ids
    feed[names.get("attention_mask", _input_names[1])] = attention_mask
    out = _session.run(_output_names, feed)[0]
    if out.ndim == 3:  # last_hidden_state (n, seq, dim) -> mean pooling
        mask = attention_mask[:, :, None].astype(np.float32)
        pooled = (out * mask).sum(axis=1) / mask.sum(axis=1)
    else:
        pooled = out
    pooled = pooled / (np.linalg.norm(pooled, axis=1, keepdims=True) + 1e-9)
    return pooled


def cosine(a, b):
    """a,b: L2 归一化向量 -> 余弦相似度"""
    return float(np.dot(a, b))
