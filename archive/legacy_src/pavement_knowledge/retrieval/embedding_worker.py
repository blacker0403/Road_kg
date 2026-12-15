"""Local-only BGE-M3 dense CLS pooling, run in the configured torch runtime."""

import json
import sys
from pathlib import Path

import numpy as np
import torch
from transformers import AutoModel, AutoTokenizer


def main():
    model_path, task, output, batch, length = sys.argv[1:]
    device = "cuda" if torch.cuda.is_available() else "cpu"
    tokenizer = AutoTokenizer.from_pretrained(model_path, local_files_only=True)
    model = AutoModel.from_pretrained(
        model_path,
        local_files_only=True,
        dtype=torch.float16 if device == "cuda" else torch.float32,
    )
    model.to(device).eval()
    texts = json.loads(Path(task).read_text("utf8"))
    result = np.empty((len(texts), model.config.hidden_size), dtype=np.float32)
    order = sorted(range(len(texts)), key=lambda i: len(texts[i]))
    with torch.inference_mode():
        for start in range(0, len(order), int(batch)):
            ids = order[start : start + int(batch)]
            inputs = tokenizer(
                [texts[i] for i in ids],
                padding=True,
                truncation=True,
                max_length=int(length),
                return_tensors="pt",
            ).to(device)
            vec = model(**inputs).last_hidden_state[:, 0].float()
            result[ids] = torch.nn.functional.normalize(vec).cpu().numpy()
    np.save(output, result)


if __name__ == "__main__":
    main()
