#!/usr/bin/env python3
"""只读 GGUF 元数据 / 张量索引解析器（Easy-LLM-Accelerator P0）。

本脚本只读取 GGUF 文件头、键值元数据和张量信息表，不加载权重、不运行推理、
不修改模型文件。输出为 JSON，可用于模型格式审计、兼容性矩阵与后端接口设计。

用法：
    python scripts/gguf_inspect.py --input <model.gguf> --out <evidence/models/gguf_xxx.json>
    python scripts/gguf_inspect.py --input <model.gguf> --out <...> --sha256

支持：GGUF v1/v2/v3（以 v3 为主），小端序；元数据值类型全部 13 种；ggml 张量类型
覆盖 F32/F16/BF16、Q4_0..Q8_0、K-quants、IQ 系列、I8..F64 等常见类型。

脚本不依赖第三方库，仅使用 Python 标准库。输出字段见 evidence/models/README 或
MODEL_FORMAT_SPECIFICATION.md。
"""

from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import os
import re
import struct
import sys
from pathlib import Path

GGUF_MAGIC = b"GGUF"
SCHEMA = "easy-llm-accelerator.gguf_inspect.v1"
PARSER_VERSION = "1.0.0"

# GGUF 元数据值类型（gguf.h: gguf_type）
VALUE_TYPES = {
    0: ("UINT8", "<B", 1),
    1: ("INT8", "<b", 1),
    2: ("UINT16", "<H", 2),
    3: ("INT16", "<h", 2),
    4: ("UINT32", "<I", 4),
    5: ("INT32", "<i", 4),
    6: ("FLOAT32", "<f", 4),
    7: ("BOOL", "<?", 1),
    8: ("STRING", None, None),
    9: ("ARRAY", None, None),
    10: ("UINT64", "<Q", 8),
    11: ("INT64", "<q", 8),
    12: ("FLOAT64", "<d", 8),
}

# ggml 张量类型：id -> (名称, 每块元素数, 每块字节数)。来源：ggml.h / gguf-py。
# 仅用于计算张量字节数与 BPW；若遇到未知类型，脚本会显式标记而不是猜测。
GGML_TYPES = {
    0: ("F32", 1, 4),
    1: ("F16", 1, 2),
    2: ("Q4_0", 32, 18),
    3: ("Q4_1", 32, 20),
    6: ("Q5_0", 32, 22),
    7: ("Q5_1", 32, 24),
    8: ("Q8_0", 32, 34),
    9: ("Q8_1", 32, 36),
    10: ("Q2_K", 256, 84),
    11: ("Q3_K", 256, 110),
    12: ("Q4_K", 256, 144),
    13: ("Q5_K", 256, 176),
    14: ("Q6_K", 256, 210),
    15: ("Q8_K", 256, 292),
    16: ("IQ2_XXS", 256, 66),
    17: ("IQ2_XS", 256, 74),
    18: ("IQ3_XXS", 256, 98),
    19: ("IQ1_S", 256, 50),
    20: ("IQ4_NL", 32, 18),
    21: ("IQ3_S", 256, 110),
    22: ("IQ2_S", 256, 82),
    23: ("IQ4_XS", 256, 136),
    24: ("I8", 1, 1),
    25: ("I16", 1, 2),
    26: ("I32", 1, 4),
    27: ("I64", 1, 8),
    28: ("F64", 1, 8),
    29: ("IQ1_M", 256, 56),
    30: ("BF16", 1, 2),
    34: ("TQ1_0", 256, 54),
    35: ("TQ2_0", 256, 66),
    36: ("MXFP4", 32, 17),
}

# general.file_type -> (llama.cpp 名称, 量化族)
# 注意：数值与当前 llama.cpp llama_ftype 枚举保持一致（Q4_K_M = 15），
# 不能沿用旧版 gguf-py 的 Q4_0..Q8_0 连续编号。已用 llama-server 日志
# “general.file_type=15 → file type = Q4_K - Medium”交叉校验。
FILE_TYPES = {
    0: ("ALL_F32", "F32"),
    1: ("MOSTLY_F16", "F16"),
    2: ("MOSTLY_Q4_0", "Q4_0"),
    3: ("MOSTLY_Q4_1", "Q4_1"),
    7: ("MOSTLY_Q8_0", "Q8_0"),
    8: ("MOSTLY_Q5_0", "Q5_0"),
    9: ("MOSTLY_Q5_1", "Q5_1"),
    10: ("MOSTLY_Q2_K", "Q2_K"),
    11: ("MOSTLY_Q3_K_S", "Q3_K_S"),
    12: ("MOSTLY_Q3_K_M", "Q3_K_M"),
    13: ("MOSTLY_Q3_K_L", "Q3_K_L"),
    14: ("MOSTLY_Q4_K_S", "Q4_K_S"),
    15: ("MOSTLY_Q4_K_M", "Q4_K_M"),
    16: ("MOSTLY_Q5_K_S", "Q5_K_S"),
    17: ("MOSTLY_Q5_K_M", "Q5_K_M"),
    18: ("MOSTLY_Q6_K", "Q6_K"),
    19: ("MOSTLY_IQ2_XXS", "IQ2_XXS"),
    20: ("MOSTLY_IQ2_XS", "IQ2_XS"),
    21: ("MOSTLY_Q2_K_S", "Q2_K_S"),
    22: ("MOSTLY_IQ3_XS", "IQ3_XS"),
    23: ("MOSTLY_IQ3_XXS", "IQ3_XXS"),
    24: ("MOSTLY_IQ1_S", "IQ1_S"),
    25: ("MOSTLY_IQ4_NL", "IQ4_NL"),
    26: ("MOSTLY_IQ3_S", "IQ3_S"),
    27: ("MOSTLY_IQ3_M", "IQ3_M"),
    28: ("MOSTLY_IQ2_S", "IQ2_S"),
    29: ("MOSTLY_IQ2_M", "IQ2_M"),
    30: ("MOSTLY_IQ4_XS", "IQ4_XS"),
    31: ("MOSTLY_IQ1_M", "IQ1_M"),
    32: ("MOSTLY_BF16", "BF16"),
    33: ("MOSTLY_Q4_0_4_4", "Q4_0"),
    34: ("MOSTLY_Q4_0_4_8", "Q4_0"),
    35: ("MOSTLY_Q4_0_8_8", "Q4_0"),
    36: ("MOSTLY_TQ1_0", "TQ1_0"),
    37: ("MOSTLY_TQ2_0", "TQ2_0"),
    38: ("MOSTLY_MXFP4_MOE", "MXFP4"),
}

# 与 llama.cpp 日志中的 "file type   = Q4_K - Medium" 对应的可读标签。
FILE_TYPE_LABELS = {
    "MOSTLY_Q4_K_M": "Q4_K_M",
    "MOSTLY_Q4_K_S": "Q4_K_S",
    "MOSTLY_Q5_K_M": "Q5_K_M",
    "MOSTLY_Q5_K_S": "Q5_K_S",
    "MOSTLY_Q6_K": "Q6_K",
    "MOSTLY_Q3_K_M": "Q3_K_M",
    "MOSTLY_Q3_K_L": "Q3_K_L",
    "MOSTLY_Q3_K_S": "Q3_K_S",
    "MOSTLY_Q2_K": "Q2_K",
}

# llama_model_ftype_name() 风格的可读标签（用于与 llama-server 日志逐字对照）。
FILE_TYPE_READABLE = {
    "MOSTLY_Q4_K_M": "Q4_K - Medium",
    "MOSTLY_Q4_K_S": "Q4_K - Small",
    "MOSTLY_Q5_K_M": "Q5_K - Medium",
    "MOSTLY_Q5_K_S": "Q5_K - Small",
    "MOSTLY_Q6_K": "Q6_K",
    "MOSTLY_Q3_K_M": "Q3_K - Medium",
    "MOSTLY_Q3_K_L": "Q3_K - Large",
    "MOSTLY_Q3_K_S": "Q3_K - Small",
    "MOSTLY_Q2_K": "Q2_K - Medium",
}

TOKEN_TYPE_NAMES = {
    1: "NORMAL",
    2: "UNKNOWN",
    3: "CONTROL",
    4: "USER_DEFINED",
    5: "UNUSED",
    6: "BYTE",
}


class GgufFormatError(ValueError):
    """GGUF 结构不符合预期时抛出。"""


class Reader:
    """带偏移跟踪的小端序二进制读取器（只读）。"""

    def __init__(self, fh, size: int):
        self.fh = fh
        self.size = size

    def tell(self) -> int:
        return self.fh.tell()

    def read(self, n: int) -> bytes:
        data = self.fh.read(n)
        if len(data) != n:
            raise GgufFormatError(
                f"unexpected EOF at offset {self.fh.tell() - len(data)}: wanted {n} bytes, got {len(data)}"
            )
        return data

    def u8(self) -> int:
        return struct.unpack("<B", self.read(1))[0]

    def u32(self) -> int:
        return struct.unpack("<I", self.read(4))[0]

    def u64(self) -> int:
        return struct.unpack("<Q", self.read(8))[0]

    def string(self) -> str:
        n = self.u64()
        if n > 512 * 1024 * 1024:
            raise GgufFormatError(f"implausible string length {n} at offset {self.fh.tell() - 8}")
        return self.read(n).decode("utf-8", errors="replace")


def _align(value: int, alignment: int) -> int:
    return (value + alignment - 1) // alignment * alignment


def read_value(r: Reader, value_type: int):
    """读取一个 GGUF 元数据值；ARRAY 返回 (元素类型, list)。"""
    if value_type not in VALUE_TYPES:
        raise GgufFormatError(f"unknown GGUF metadata value type {value_type} at offset {r.tell() - 4}")
    name, fmt, _size = VALUE_TYPES[value_type]
    if name == "STRING":
        return r.string()
    if name == "ARRAY":
        elem_type = r.u32()
        count = r.u64()
        if elem_type == 8:
            return (elem_type, [r.string() for _ in range(count)])
        if elem_type not in VALUE_TYPES:
            raise GgufFormatError(f"unknown array element type {elem_type} at offset {r.tell() - 4}")
        _n, efmt, esize = VALUE_TYPES[elem_type]
        # 一次读取全部元素，避免逐元素调用 overhead；仍是严格按类型解析。
        raw = r.read(esize * count)
        values = list(struct.unpack("<" + efmt[1] * count, raw))
        return (elem_type, values)
    return struct.unpack(fmt, r.read(_size))[0]


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(8 * 1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _norm_key(key: str) -> str:
    """把元数据 key 归一化为便于查询的形式（保留原 key 的别名列表）。"""
    return key


def _get(metadata: dict, key: str, default=None):
    return metadata.get(key, default)


def _first_present(metadata: dict, candidates):
    for key in candidates:
        if key in metadata:
            return key, metadata[key]
    return None, None


def _arch_float(metadata: dict, arch: str, suffix: str, default=None):
    return metadata.get(f"{arch}.{suffix}", default)


def _detect_template_features(template: str) -> dict:
    """仅做字符串特征检测，不执行 Jinja；结论是“模板包含/不包含标记”，
    不等价于运行时能力验证。兼容性矩阵中的 PASS/NOT_TESTED 以实测为准。"""
    low = template.lower()
    return {
        "mentions_tools": "tools" in low,
        "mentions_tool_call_tags": ("<tool_call>" in template) or ("<|python_tag|>" in template) or ("tool_call" in low),
        "mentions_im_start": "<|im_start|>" in template,
        "mentions_llama3_headers": "<|start_header_id|>" in template,
        "mentions_system_role": "system" in low,
        "mentions_thinking_or_reasoning": any(
            marker in low
            for marker in (
                "<think",
                "thinking",
                "reasoning_content",
                "reasoning_effort",
                "enable_thinking",
                "reasoning",
            )
        ),
        "note": "基于 chat_template 文本的启发式检测；不代表真实推理/工具调用已实测。",
    }


def _summarize_tokenizer(metadata: dict, meta_types: dict) -> dict:
    def arr(key):
        v = metadata.get(key)
        if isinstance(v, list):
            return v
        if isinstance(v, dict) and v.get("__array__"):
            # 理论上不会走到：summary 在裁剪之前构建。
            return []
        return []

    tokens = arr("tokenizer.ggml.tokens")
    token_types = arr("tokenizer.ggml.token_type")
    merges = arr("tokenizer.ggml.merges")

    hist: dict[str, int] = {}
    if token_types:
        for t in token_types:
            name = TOKEN_TYPE_NAMES.get(int(t), f"UNKNOWN_{t}")
            hist[name] = hist.get(name, 0) + 1

    special = []
    if tokens and token_types and len(tokens) == len(token_types):
        for idx, (tok, typ) in enumerate(zip(tokens, token_types)):
            typ = int(typ)
            if typ in (3, 4):  # CONTROL / USER_DEFINED
                special.append({"id": idx, "token": tok, "type": TOKEN_TYPE_NAMES.get(typ, str(typ))})
                if len(special) >= 96:
                    break

    def resolve(key):
        v = metadata.get(key)
        if not isinstance(v, int):
            return None
        if 0 <= v < len(tokens):
            return tokens[v]
        return None

    return {
        "model": metadata.get("tokenizer.ggml.model"),
        "pre": metadata.get("tokenizer.ggml.pre"),
        "token_count": len(tokens),
        "merges_count": len(merges),
        "token_type_histogram": hist,
        "special_tokens_sample": special,
        "bos_token_id": metadata.get("tokenizer.ggml.bos_token_id"),
        "eos_token_id": metadata.get("tokenizer.ggml.eos_token_id"),
        "eot_token_id": metadata.get("tokenizer.ggml.eot_token_id"),
        "pad_token_id": metadata.get("tokenizer.ggml.padding_token_id"),
        "unknown_token_id": metadata.get("tokenizer.ggml.unknown_token_id"),
        "add_bos_token": metadata.get("tokenizer.ggml.add_bos_token"),
        "add_eos_token": metadata.get("tokenizer.ggml.add_eos_token"),
        "bos_token": resolve("tokenizer.ggml.bos_token_id"),
        "eos_token": resolve("tokenizer.ggml.eos_token_id"),
        "padding_token": resolve("tokenizer.ggml.padding_token_id"),
        "prefix_token_id": metadata.get("tokenizer.ggml.prefix_token_id"),
        "suffix_token_id": metadata.get("tokenizer.ggml.suffix_token_id"),
        "middle_token_id": metadata.get("tokenizer.ggml.middle_token_id"),
    }


def inspect(path: Path, compute_sha256: bool = False) -> dict:
    stat = path.stat()
    with path.open("rb") as fh:
        r = Reader(fh, stat.st_size)
        magic = r.read(4)
        if magic != GGUF_MAGIC:
            raise GgufFormatError(f"{path}: not a GGUF file (magic={magic!r})")
        version = r.u32()
        if version not in (1, 2, 3):
            raise GgufFormatError(f"{path}: unsupported GGUF version {version}")
        tensor_count = r.u64()
        kv_count = r.u64()

        metadata: dict = {}
        meta_types: dict = {}
        for _ in range(kv_count):
            key = r.string()
            vtype = r.u32()
            tname = VALUE_TYPES.get(vtype, (f"UNKNOWN_{vtype}",))[0]
            value = read_value(r, vtype)
            if isinstance(value, tuple) and len(value) == 2 and vtype == 9:
                elem_type, vals = value
                metadata[key] = vals
                meta_types[key] = f"ARRAY[{VALUE_TYPES.get(elem_type, (str(elem_type),))[0]}]"
            else:
                metadata[key] = value
                meta_types[key] = tname

        tensors = []
        max_end = 0
        for _ in range(tensor_count):
            name = r.string()
            n_dims = r.u32()
            dims = [r.u64() for _ in range(n_dims)]
            ggml_type = r.u32()
            offset = r.u64()
            type_name, block, block_bytes = GGML_TYPES.get(ggml_type, (f"UNKNOWN_{ggml_type}", None, None))
            n_elements = 1
            for d in dims:
                n_elements *= d
            bytes_ = None
            if block is not None:
                if n_elements % block != 0:
                    bytes_ = None
                else:
                    bytes_ = n_elements // block * block_bytes
                if bytes_ is not None:
                    max_end = max(max_end, offset + bytes_)
            tensors.append(
                {
                    "name": name,
                    "dims": dims,
                    "ggml_type_id": ggml_type,
                    "ggml_type": type_name,
                    "offset": offset,
                    "n_elements": n_elements,
                    "bytes": bytes_,
                }
            )
        info_end = r.tell()

    alignment = int(metadata.get("general.alignment", 32) or 32)
    if alignment <= 0 or alignment & (alignment - 1):
        alignment = 32
    data_offset = _align(info_end, alignment)

    # ---- 身份与量化 ----
    file_type = metadata.get("general.file_type")
    file_type_name = FILE_TYPES.get(file_type, (f"UNKNOWN_{file_type}", "UNKNOWN"))[0] if isinstance(file_type, int) else None
    quant_label = FILE_TYPE_LABELS.get(file_type_name, file_type_name)

    type_counts: dict[str, int] = {}
    type_bytes: dict[str, int] = {}
    type_elements: dict[str, int] = {}
    unknown_types = []
    for t in tensors:
        key = t["ggml_type"]
        type_counts[key] = type_counts.get(key, 0) + 1
        type_elements[key] = type_elements.get(key, 0) + t["n_elements"]
        if t["bytes"] is None:
            if key not in unknown_types:
                unknown_types.append(key)
        else:
            type_bytes[key] = type_bytes.get(key, 0) + t["bytes"]

    total_tensor_bytes = sum(type_bytes.values()) if not unknown_types else None
    total_elements = sum(t["n_elements"] for t in tensors)
    bpw = (total_tensor_bytes * 8.0 / total_elements) if total_tensor_bytes and total_elements else None
    tensor_layout_consistent = (
        total_tensor_bytes is not None
        and len(tensors) > 0
        and max_end <= stat.st_size - data_offset
        and (max_end == stat.st_size - data_offset or stat.st_size - data_offset - max_end < alignment)
    )

    # ---- 架构 ----
    arch = metadata.get("general.architecture")
    arch_info: dict = {"architecture": arch}
    if isinstance(arch, str):
        def g(suffix, key_suffix=None):
            return metadata.get(f"{arch}.{key_suffix or suffix}")

        block_count = g("block_count")
        head_count = g("attention.head_count")
        head_count_kv = g("attention.head_count_kv")
        embedding_length = g("embedding_length")
        head_dim = None
        if isinstance(embedding_length, int) and isinstance(head_count, int) and head_count:
            head_dim = embedding_length // head_count
        rope_dim = g("rope.dimension_count")
        if rope_dim is None and head_dim is not None:
            rope_dim = head_dim
        gqa = None
        if isinstance(head_count, int) and isinstance(head_count_kv, int) and head_count_kv:
            gqa = head_count // head_count_kv

        rms_eps = _first_present(metadata, [f"{arch}.attention.layer_norm_rms_epsilon", f"{arch}.attention.layer_norm_epsilon"])
        rope_keys = {
            k: metadata[k]
            for k in metadata
            if k.startswith(f"{arch}.rope.") or k.startswith(f"{arch}.context_length")
        }
        arch_info.update(
            {
                "block_count": block_count,
                "context_length": g("context_length"),
                "embedding_length": embedding_length,
                "feed_forward_length": g("feed_forward_length"),
                "head_count": head_count,
                "head_count_kv": head_count_kv,
                "gqa_ratio": gqa,
                "head_dim": head_dim,
                "rope_dimension_count": rope_dim,
                "rope_dimension_count_from_metadata": g("rope.dimension_count"),
                "rope_freq_base": g("rope.freq_base"),
                "rope_scaling": {k: v for k, v in rope_keys.items() if "scaling" in k},
                "rope_type": g("rope.type"),
                "rms_norm_epsilon": rms_eps[1],
                "vocab_size": g("vocab_size"),
                "expert_count": g("expert_count"),
                "expert_used_count": g("expert_used_count"),
                "attention_causal": g("attention.causal"),
                "attention_sliding_window": g("attention.sliding_window"),
                "all_rope_and_context_metadata": rope_keys,
            }
        )
        arch_info["derived"] = {
            "head_dim_from_embd_div_heads": head_dim,
            "effective_rope_dim": rope_dim,
            "gqa_ratio_heads_per_kv_head": gqa,
            "note": "derived 字段由元数据推导，未写入 GGUF；最终以 llama.cpp 加载日志为准。",
        }

    tokenizer = _summarize_tokenizer(metadata, meta_types)
    if isinstance(arch, str) and isinstance(arch_info, dict):
        # 部分 GGUF（如 qwen2）不写 <arch>.vocab_size，但 tokenizer 词表长度即有效 n_vocab。
        arch_info["vocab_size_from_tokenizer"] = tokenizer["token_count"]
        if arch_info.get("vocab_size") is None:
            arch_info["vocab_size_effective"] = tokenizer["token_count"]
            arch_info["vocab_size_effective_source"] = "tokenizer.ggml.tokens.length（元数据未写 <arch>.vocab_size）"
        else:
            arch_info["vocab_size_effective"] = arch_info["vocab_size"]
            arch_info["vocab_size_effective_source"] = f"{arch}.vocab_size"

    template = metadata.get("tokenizer.chat_template")
    if isinstance(template, str):
        template_info = {
            "present": True,
            "source_key": "tokenizer.chat_template",
            "length_chars": len(template),
            "sha256": hashlib.sha256(template.encode("utf-8")).hexdigest(),
            "features": _detect_template_features(template),
            "text": template,
        }
    else:
        template_info = {"present": False, "source_key": None, "features": _detect_template_features("")}

    # ---- 分片 ----
    split_keys = {k: v for k, v in metadata.items() if k.startswith("general.split")}
    split_count = metadata.get("general.split.count")
    shard_count = int(split_count) if isinstance(split_count, int) else 1
    sharding = {
        "is_sharded": bool(split_count and int(split_count) > 1),
        "shard_count": shard_count,
        "split_metadata": split_keys,
        "manifest_model_layer_count": None,  # 由外部 manifest 审计补充；本脚本只看单文件。
        "single_file_layout_consistent": tensor_layout_consistent,
        "note": "未发现 general.split.* 且张量区与文件大小吻合，按单文件（单分片）处理；多文件分片需结合 manifest/目录审计。",
    }

    # ---- 元数据裁剪：数组型大字段只保留摘要，scalar/短数组/模板保留 ----
    trimmed_metadata = {}
    for k, v in metadata.items():
        if k in ("tokenizer.ggml.tokens", "tokenizer.ggml.token_type", "tokenizer.ggml.merges"):
            trimmed_metadata[k] = {"__array_omitted__": True, "count": len(v) if isinstance(v, list) else None}
        elif isinstance(v, list) and len(v) > 64:
            trimmed_metadata[k] = {"__array_omitted__": True, "count": len(v), "first_8": v[:8]}
        else:
            trimmed_metadata[k] = v

    result = {
        "schema": SCHEMA,
        "parser": {"name": "scripts/gguf_inspect.py", "version": PARSER_VERSION},
        "inspected_at_utc": _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": {
            "path": str(path),
            "name": path.name,
            "size_bytes": stat.st_size,
            "size_gib": round(stat.st_size / (1024 ** 3), 4),
            "sha256": _sha256_file(path) if compute_sha256 else None,
            "sha256_computed": bool(compute_sha256),
            "sha256_expected_from_filename": (
                path.name[len("sha256-") :] if re.fullmatch(r"sha256-[0-9a-f]{64}", path.name) else None
            ),
            "mtime_utc": _dt.datetime.fromtimestamp(stat.st_mtime, _dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        },
        "gguf": {
            "magic": "GGUF",
            "version": version,
            "version_name": {1: "GGUF V1", 2: "GGUF V2", 3: "GGUF V3 (latest)"}.get(version, f"GGUF V{version}"),
            "tensor_count": tensor_count,
            "metadata_kv_count": kv_count,
            "alignment": alignment,
            "metadata_end_offset": info_end,
            "data_offset": data_offset,
            "tensor_data_bytes": total_tensor_bytes,
            "tensor_data_end_max": max_end,
            "file_size_bytes": stat.st_size,
            "tensor_layout_consistent": tensor_layout_consistent,
            "unknown_tensor_types": unknown_types,
        },
        "identity": {
            "architecture": arch,
            "name": metadata.get("general.name"),
            "basename": metadata.get("general.basename"),
            "size_label": metadata.get("general.size_label"),
            "finetune": metadata.get("general.finetune"),
            "type": metadata.get("general.type"),
            "license": metadata.get("general.license"),
            "license_link": metadata.get("general.license.link"),
            "tags": metadata.get("general.tags"),
            "languages": metadata.get("general.languages"),
            "base_model_count": metadata.get("general.base_model.count"),
            "base_model": {
                k: v for k, v in metadata.items() if k.startswith("general.base_model.0.")
            },
            "quantization_version": metadata.get("general.quantization_version"),
            "file_type": file_type,
            "file_type_name": file_type_name,
            "quant_label": quant_label,
            "source_repo_url": (metadata.get("general.base_model.0.repo_url") if isinstance(metadata.get("general.base_model.0.repo_url"), str) else None),
            "source_url": metadata.get("general.source.url"),
            "repo_url": metadata.get("general.repo_url"),
        },
        "architecture": arch_info,
        "tokenizer": tokenizer,
        "chat_template": template_info,
        "quantization": {
            "file_type": file_type,
            "file_type_name": file_type_name,
            "quant_label": quant_label,
            "quant_label_readable": FILE_TYPE_READABLE.get(file_type_name, file_type_name),
            "quantization_version": metadata.get("general.quantization_version"),
            "tensor_type_counts": type_counts,
            "tensor_type_bytes": type_bytes,
            "tensor_type_elements": type_elements,
            "total_tensors": len(tensors),
            "total_tensor_bytes": total_tensor_bytes,
            "total_parameters": total_elements,
            "total_parameters_billions": round(total_elements / 1e9, 3) if total_elements else None,
            "bits_per_weight": round(bpw, 4) if bpw else None,
            "unknown_tensor_types": unknown_types,
        },
        "sharding": sharding,
        "tensor_names": [t["name"] for t in tensors],
        "tensors": tensors,
        "metadata_types": meta_types,
        "metadata": trimmed_metadata,
        "audit_notes": [
            "本文件由只读 GGUF 解析脚本生成，不包含任何推理/性能测试结果。",
            "tensor_count 为文件头声明值；tensor_data_bytes 为按 ggml 类型块大小计算的张量存储字节数。",
            "是否可被特定后端加载、GPU 完整 offload、真实推理/Thinking/Tool Calling 结果见 MODEL_TEST_RESULTS.md 与 evidence/models/model_tests/。",
        ],
    }

    # 名称与文件大小自洽性提示
    result["consistency"] = {
        "gguf_magic_ok": True,
        "sha256_matches_filename": (
            None
            if not compute_sha256
            else (
                result["source"]["sha256_expected_from_filename"] is None
                or result["source"]["sha256"] == result["source"]["sha256_expected_from_filename"]
            )
        ),
        "tensor_data_within_file": bool(total_tensor_bytes is not None and data_offset + max_end <= stat.st_size),
        "tensor_layout_consistent": tensor_layout_consistent,
        "notes": [],
    }
    if unknown_types:
        result["consistency"]["notes"].append(f"存在未知 ggml 类型：{unknown_types}，张量字节数不完整。")
    if not tensor_layout_consistent:
        result["consistency"]["notes"].append(
            "张量区末端与文件大小不吻合：可能存在分片、额外尾部数据或对齐差异，需结合 manifest 审计。"
        )
    return result


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="只读解析 GGUF 元数据与张量索引，输出 JSON")
    ap.add_argument("--input", "-i", required=True, help="GGUF 文件路径（只读）")
    ap.add_argument("--out", "-o", default=None, help="输出 JSON 路径；缺省打印到 stdout")
    ap.add_argument("--sha256", action="store_true", help="同时计算整个文件 SHA-256（较慢，但只读）")
    args = ap.parse_args(argv)

    path = Path(args.input)
    if not path.is_file():
        print(f"error: input not found: {path}", file=sys.stderr)
        return 2
    try:
        result = inspect(path, compute_sha256=args.sha256)
    except GgufFormatError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text + "\n", encoding="utf-8")
        print(f"wrote {out} ({out.stat().st_size} bytes)")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
