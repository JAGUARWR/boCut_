"""Лёгкий CPU-эмбеддер Multilingual-E5 (ONNX + tokenizers + numpy, без torch/transformers)."""
from __future__ import annotations

import gc
import os
from collections.abc import Callable, Sequence
from pathlib import Path

import numpy as np

from core import models_manager
from core.runtime import CancelledError


class E5Embedder:
    """Обёртка над model_quantized.onnx и tokenizer.json для семантического скоринга на CPU."""

    def __init__(
        self,
        onnx_path: Path | str | None = None,
        tokenizer_path: Path | str | None = None,
        *,
        max_length: int = 192,
        log_fn: Callable[[str], None] | None = None,
        cancel_event=None,
        stage_cb: Callable[[str], None] | None = None,
    ) -> None:
        import onnxruntime as ort
        from tokenizers import Tokenizer

        if onnx_path is None or tokenizer_path is None:
            onnx_p, tok_p = models_manager.ensure_e5_model(
                log_fn=log_fn,
                cancel_event=cancel_event,
            )
        else:
            onnx_p, tok_p = Path(onnx_path), Path(tokenizer_path)

        if stage_cb is not None:
            stage_cb("load_tokenizer")
        self._tokenizer = Tokenizer.from_file(str(tok_p))
        self._tokenizer.enable_truncation(max_length=max_length)
        self._tokenizer.enable_padding(pad_id=1, pad_token="<pad>")

        if stage_cb is not None:
            stage_cb("load_onnx_session")
        sess_opts = ort.SessionOptions()
        sess_opts.inter_op_num_threads = 1
        # Не даём ONNX забрать все ядра: иначе UI и рендер конкурируют за CPU.
        sess_opts.intra_op_num_threads = max(1, min(4, os.cpu_count() or 2))
        sess_opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        self._session = ort.InferenceSession(
            str(onnx_p),
            sess_options=sess_opts,
            providers=["CPUExecutionProvider"],
        )
        self._input_names = {inp.name for inp in self._session.get_inputs()}

    def encode(
        self,
        texts: Sequence[str],
        *,
        prefix: str = "passage: ",
        batch_size: int = 32,
        cancel_event=None,
        on_batch: Callable[[int, int], None] | None = None,
    ) -> np.ndarray:
        """Кодирует тексты в L2-нормализованные векторы (N, D).

        Батчи фиксированного размера, отмена проверяется перед каждым батчем.
        """
        if not texts:
            return np.zeros((0, 384), dtype=np.float32)

        prefixed = [f"{prefix}{t.strip()}" for t in texts]
        all_vecs: list[np.ndarray] = []
        total_batches = (len(prefixed) + batch_size - 1) // batch_size

        for batch_idx, start in enumerate(range(0, len(prefixed), batch_size), start=1):
            if cancel_event is not None and cancel_event.is_set():
                raise CancelledError("Умный поиск отменён пользователем")
            if on_batch is not None:
                on_batch(batch_idx, total_batches)

            batch = prefixed[start : start + batch_size]
            encoded = self._tokenizer.encode_batch(batch)
            input_ids = np.array([e.ids for e in encoded], dtype=np.int64)
            attention_mask = np.array([e.attention_mask for e in encoded], dtype=np.int64)

            feeds: dict[str, np.ndarray] = {
                "input_ids": input_ids,
                "attention_mask": attention_mask,
            }
            if "token_type_ids" in self._input_names:
                feeds["token_type_ids"] = np.zeros_like(input_ids, dtype=np.int64)

            outputs = self._session.run(None, feeds)
            last_hidden = outputs[0].astype(np.float32)  # (B, L, D)
            mask = attention_mask[:, :, None].astype(np.float32)
            summed = (last_hidden * mask).sum(axis=1)
            counts = np.clip(mask.sum(axis=1), 1e-9, None)
            pooled = summed / counts

            norms = np.linalg.norm(pooled, axis=1, keepdims=True)
            normed = pooled / np.clip(norms, 1e-9, None)
            all_vecs.append(normed.astype(np.float32))

        return np.vstack(all_vecs)

    def close(self) -> None:
        self._session = None
        self._tokenizer = None
        gc.collect()
