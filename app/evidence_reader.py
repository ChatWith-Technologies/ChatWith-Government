"""On-device text comparison. No network, generation, tools or instruction execution."""

import hashlib
import math
from functools import lru_cache
from pathlib import Path
from threading import Lock

MODEL = "cross-encoder/nli-deberta-v3-small"
REVISION = "fa2804872c3b4bd748f38c0185cc85775361e735"
FILES = {
    "tokenizer.json": "5124ef2ead1a10a717703bc436de7f353da76d6340e4587719b42b1693707964",  # gitleaks:allow (public HuggingFace tokenizer.json SHA-256)
    "onnx/model_quint8_avx2.onnx": "03c2221313dc0c3eac9cec1f746d1319d33f2c2901fcce1c0f08f4daac9b6dae",
}
LOCK = Lock()


def verified(path, digest):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest() == digest


@lru_cache(maxsize=1)
def load(folder):
    files = [folder / Path(file).name for file in FILES]
    if not all(
        verified(file, sha) for file, sha in zip(files, FILES.values(), strict=True)
    ):
        raise ValueError("Reader files changed")
    import onnxruntime as ort
    from tokenizers import Tokenizer

    ort.disable_telemetry_events()
    options = ort.SessionOptions()
    options.intra_op_num_threads = 4
    tokens = Tokenizer.from_file(str(files[0]))
    tokens.enable_padding(pad_id=0)
    tokens.no_truncation()
    session = ort.InferenceSession(
        str(files[1]), sess_options=options, providers=["CPUExecutionProvider"]
    )
    return tokens, session


def score(folder, pairs):
    try:
        return _score(folder, pairs)
    except Exception as exc:
        # Runtime-specific graph/session errors must not disable manual review.
        raise RuntimeError("Local text comparison unavailable") from exc


def _score(folder, pairs):
    """Return a conservative screen result, never a probability of truth."""
    with LOCK:
        tokenizer, session = load(folder)
        import numpy as np

        results = []
        for i in range(0, len(pairs), 4):
            batch = pairs[i : i + 4]
            codes = tokenizer.encode_batch(batch)
            if any(len(row.ids) > 512 for row in codes):
                raise ValueError("Passage is too long")
            inputs = {
                "input_ids": np.array([c.ids for c in codes], dtype=np.int64),
                "attention_mask": np.array(
                    [c.attention_mask for c in codes], dtype=np.int64
                ),
            }
            for logits in session.run(None, inputs)[0]:
                # Pinned model labels are contradiction, entailment, neutral.
                weights = [math.exp(float(v - max(logits))) for v in logits]
                results.append(tuple(v / sum(weights) for v in weights))
        return results
