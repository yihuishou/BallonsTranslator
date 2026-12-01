"""Build the precomputed prompt embeddings used by the FLUX.2 inpainting modules.

The flux2 inpainting modules run without a text encoder: they feed one fixed
``prompt_embeds`` tensor to the pipeline instead of keeping Qwen3 resident. That
tensor is tied to the model size (7680 dims for 4B, 12288 for 9B), so each size
needs its own file. This script produces them once; the encoder can be removed
from disk afterwards.

    python scripts/make_flux2_inpaint_embeds.py --model 9b

The encoder is downloaded from Hugging Face on first use. The endpoint defaults
to the mirror configured in ``config/config.json``.
"""

from __future__ import annotations

import argparse
import gc
import json
import os
import os.path as osp
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]

TARGETS = {
    '4b': {
        'encoder': 'Qwen/Qwen3-4B',
        'dims': 7680,
        'out': 'data/models/flux2_inpaint_prompt.safetensors',
    },
    '9b': {
        'encoder': 'Qwen/Qwen3-8B',
        'dims': 12288,
        'out': 'data/models/flux2_inpaint_prompt_9b.safetensors',
    },
}

DEFAULT_PROMPT = (
    'Remove all text, lettering and speech bubbles from this comic page, '
    'then rebuild the background so it matches the surrounding artwork.'
)

# Same taps the FLUX.2 pipelines use; both Qwen3 sizes have 36 layers.
TEXT_ENCODER_LAYERS = (9, 18, 27)


def configured_mirror() -> str | None:
    """Return the mirror saved by the app, if any."""
    config_path = PROJECT_ROOT / 'config' / 'config.json'
    try:
        config = json.loads(config_path.read_text(encoding='utf8'))
    except Exception:
        return None
    mirrors = config.get('mirrors')
    if not isinstance(mirrors, dict):
        return None
    mirror = mirrors.get('huggingface')
    return mirror if isinstance(mirror, str) and mirror.strip() else None


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        '--model',
        choices=sorted(TARGETS),
        required=True,
        help='Inpainter size the embeddings are built for.',
    )
    parser.add_argument(
        '--text-encoder',
        default=None,
        help='Local directory or repo id of the Qwen3 encoder '
             '(defaults to the size paired with --model).',
    )
    parser.add_argument('--prompt', default=DEFAULT_PROMPT, help='Prompt to encode.')
    parser.add_argument('--out', default=None, help='Output .safetensors path.')
    parser.add_argument(
        '--device',
        default='auto',
        choices=('auto', 'cuda', 'cpu'),
    )
    parser.add_argument(
        '--dtype',
        default='bf16',
        choices=('bf16', 'fp32'),
    )
    parser.add_argument(
        '--force',
        action='store_true',
        help='Overwrite an existing embeddings file.',
    )
    parser.add_argument(
        '--endpoint',
        default=None,
        help='Hugging Face endpoint; defaults to the mirror in config.json.',
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    target = TARGETS[args.model]

    endpoint = args.endpoint or configured_mirror()
    if endpoint:
        os.environ['HF_ENDPOINT'] = endpoint
        print(f'Using Hugging Face endpoint: {endpoint}')
    if os.environ.get('TRANSFORMERS_OFFLINE') or os.environ.get('HF_HUB_OFFLINE'):
        print('Warning: offline mode is set in this shell; downloads will fail.')

    out_path = Path(args.out or target['out'])
    if not out_path.is_absolute():
        out_path = PROJECT_ROOT / out_path
    if out_path.exists() and not args.force:
        print(f'{out_path} already exists; pass --force to overwrite it.')
        return 1

    sys.path.insert(0, str(PROJECT_ROOT))
    try:
        import torch
        from safetensors.torch import save_file
        from transformers import AutoTokenizer, Qwen3ForCausalLM
        from ballontranslator.modules.inpaint.flux_inpaint_pipeline import (
            Flux2KleinInpaintPipeline,
        )
    except ModuleNotFoundError as error:
        print(f'Missing dependency: {error.name}. Install the flux2 inpainting '
              'requirements first (diffusers>=0.37.1, transformers, safetensors).')
        return 1

    if args.device == 'auto':
        device = 'cuda' if torch.cuda.is_available() else 'cpu'
    else:
        device = args.device
    dtype = torch.bfloat16 if args.dtype == 'bf16' else torch.float32
    if device == 'cpu' and dtype is torch.bfloat16:
        print('Warning: bf16 on CPU is slow; consider --dtype fp32.')

    encoder = args.text_encoder or target['encoder']
    print(f'Loading text encoder {encoder} on {device} ({args.dtype})...')
    tokenizer = AutoTokenizer.from_pretrained(encoder)
    text_encoder = Qwen3ForCausalLM.from_pretrained(encoder, torch_dtype=dtype)
    text_encoder = text_encoder.to(device=device).eval()

    print('Encoding the prompt...')
    with torch.no_grad():
        embeds = Flux2KleinInpaintPipeline._get_qwen3_prompt_embeds(
            text_encoder=text_encoder,
            tokenizer=tokenizer,
            prompt=args.prompt,
            dtype=dtype,
            device=device,
            max_sequence_length=512,
            hidden_states_layers=TEXT_ENCODER_LAYERS,
        )

    expected = target['dims']
    if embeds.shape[-1] != expected:
        print(f'Unexpected embedding size {embeds.shape[-1]}, expected {expected}. '
              'The encoder does not match this model size.')
        return 1

    out_path.parent.mkdir(parents=True, exist_ok=True)
    save_file({'prompt_embeds': embeds.detach().to('cpu').contiguous()}, str(out_path))

    del text_encoder
    gc.collect()
    if device == 'cuda':
        torch.cuda.empty_cache()

    size_mb = osp.getsize(out_path) / 1024 ** 2
    print(f'Wrote {out_path} shape={tuple(embeds.shape)} dims={expected} ({size_mb:.1f} MB)')
    print('The text encoder can now be removed; the inpainter reads this file only.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
