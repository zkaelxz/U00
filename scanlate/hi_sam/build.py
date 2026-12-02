# Copyright (c) Meta Platforms, Inc. and affiliates.
# All rights reserved.

# This source code is licensed under the license found in the
# LICENSE file in the root directory of this source tree.
"""The Hi-SAM ViT-L model, the one koharu-text-sam-ts-l's weights fit. Trimmed from Hi-SAM's build.py: no
other sizes, no efficient_sam, and no pickle checkpoint loading (the weights are read from safetensors)."""

from functools import partial

import torch

from .hi_sam import HiSam
from .image_encoder import ImageEncoderViT
from .mask_decoder import MaskDecoder
from .modal_aligner import ModalAligner
from .prompt_encoder import PromptEncoder
from .transformer import TwoWayTransformer


def build_text_sam_vit_l(attn_layers: int = 1, prompt_len: int = 12) -> HiSam:
    prompt_embed_dim = 256
    image_size = 1024
    vit_patch_size = 16
    image_embedding_size = image_size // vit_patch_size
    return HiSam(
        image_encoder=ImageEncoderViT(
            depth=24,
            embed_dim=1024,
            img_size=image_size,
            mlp_ratio=4,
            norm_layer=partial(torch.nn.LayerNorm, eps=1e-6),
            num_heads=16,
            patch_size=vit_patch_size,
            qkv_bias=True,
            use_rel_pos=True,
            global_attn_indexes=[5, 11, 17, 23],
            window_size=14,
            out_chans=prompt_embed_dim,
        ),
        modal_aligner=ModalAligner(prompt_embed_dim, attn_layers=attn_layers, prompt_len=prompt_len),
        prompt_encoder=PromptEncoder(
            embed_dim=prompt_embed_dim,
            image_embedding_size=(image_embedding_size, image_embedding_size),
            input_image_size=(image_size, image_size),
            mask_in_chans=16,
        ),
        mask_decoder=MaskDecoder(
            num_multimask_outputs=3,
            transformer=TwoWayTransformer(depth=2, embedding_dim=prompt_embed_dim, mlp_dim=2048, num_heads=8),
            transformer_dim=prompt_embed_dim,
            iou_head_depth=3,
            iou_head_hidden_dim=256,
        ),
        pixel_mean=[123.675, 116.28, 103.53],
        pixel_std=[58.395, 57.12, 57.375],
    )
