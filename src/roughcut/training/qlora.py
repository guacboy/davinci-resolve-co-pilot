"""Train a small addition (LoRA) to a 4-bit language model on this computer. The model itself stays unchanged."""

import math
import os
import random
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

# Both have to be set before the imports. All files are on this computer, and no code from other people is fetched.
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["USE_HUB_KERNELS"] = "0"

import bitsandbytes  # noqa: E402
import torch  # noqa: E402
from peft import LoraConfig, get_peft_model  # noqa: E402
from transformers import AutoModelForMultimodalLM, AutoTokenizer, BitsAndBytesConfig, get_cosine_schedule_with_warmup  # noqa: E402

from roughcut.errors import TrainingError  # noqa: E402
from roughcut.schemas.training import TrainingExample  # noqa: E402

EPOCHS = 3
LEARNING_RATE = 2e-4
RANK = 16
TOGETHER = 8  # examples for each change of the weights
LONGEST_EXAMPLE = 6144  # tokens, which takes 14.5 GB of graphics memory. 8192 does not fit in 16 GB
MOST_CHECKED = 40  # held out examples that are used to measure the loss
SEED = 7
# Only the language layers. The parts of the model for pictures and sound are not used.
TRAINED_LAYERS = r".*language_model\.layers\.\d+\.(self_attn\.(q|k|v|o)_proj|mlp\.(gate|up|down)_proj)"
SETTINGS = {
    "epochs": EPOCHS, "learning_rate": LEARNING_RATE, "rank": RANK, "examples_together": TOGETHER, "seed": SEED,
}


@dataclass(frozen=True)
class Tokens:
    ids: list[int]
    answer_length: int


def read_example(tokenizer, example: TrainingExample) -> Tokens:
    """The same text llama-server gives the model, followed by the right answer."""
    question = tokenizer.apply_chat_template(
        [{"role": "system", "content": example.system}, {"role": "user", "content": example.question}],
        tokenize=False, add_generation_prompt=True, enable_thinking=False,
    )
    before = tokenizer(question, add_special_tokens=False).input_ids
    answer = tokenizer(f"{example.answer}<turn|>", add_special_tokens=False).input_ids
    return Tokens(before + answer, len(answer))


def train(
    examples: list[TrainingExample], unseen: list[TrainingExample], base: Path, folder: Path, log: Callable[[dict[str, float], int], None],
) -> list[str]:
    """Save the trained addition in the folder. Returns what was left out."""
    if not torch.cuda.is_available():
        raise TrainingError("training needs an NVIDIA graphics card and the CUDA version of torch")
    random.seed(SEED)
    torch.manual_seed(SEED)
    tokenizer = AutoTokenizer.from_pretrained(base, local_files_only=True)
    lessons, left_out = _fitting(tokenizer, examples)
    checks = _fitting(tokenizer, unseen)[0]
    if not lessons:
        raise TrainingError(f"every example is longer than {LONGEST_EXAMPLE} tokens")
    with _graphics_memory():
        model = _load(base)
        _train(model, lessons, random.sample(checks, min(len(checks), MOST_CHECKED)), folder, log)
    tokenizer.save_pretrained(folder)
    return [f"{left_out} example(s) longer than {LONGEST_EXAMPLE} tokens"] if left_out else []


def _fitting(tokenizer, examples: list[TrainingExample]) -> tuple[list[Tokens], int]:
    read = [read_example(tokenizer, example) for example in examples]
    fitting = [tokens for tokens in read if len(tokens.ids) <= LONGEST_EXAMPLE]
    return fitting, len(read) - len(fitting)


@contextmanager
def _graphics_memory() -> Iterator[None]:
    """Stop instead of using normal memory, which Windows would do silently and which is many times slower."""
    free, total = torch.cuda.mem_get_info()
    torch.cuda.set_per_process_memory_fraction(free / total)
    torch.cuda.reset_peak_memory_stats()
    try:
        yield
    except torch.cuda.OutOfMemoryError as error:
        raise TrainingError(
            f"the graphics memory is too small, {free / 2**30:.1f} of {total / 2**30:.1f} GB were free. Close Resolve and other programs that use it"
        ) from error
    finally:
        torch.cuda.empty_cache()


def _load(base: Path):
    quantized = BitsAndBytesConfig(
        load_in_4bit=True, bnb_4bit_quant_type="nf4", bnb_4bit_use_double_quant=True, bnb_4bit_compute_dtype=torch.bfloat16,
    )
    model = AutoModelForMultimodalLM.from_pretrained(
        base, quantization_config=quantized, dtype=torch.bfloat16, device_map={"": 0}, local_files_only=True,
    )
    model.requires_grad_(False)
    model.activation_checkpointing_enable({"use_reentrant": False})
    lora = LoraConfig(r=RANK, lora_alpha=2 * RANK, target_modules=TRAINED_LAYERS, task_type="CAUSAL_LM")
    return get_peft_model(model, lora)


def _train(model, lessons: list[Tokens], checks: list[Tokens], folder: Path, log: Callable[[dict[str, float], int], None]) -> None:
    weights = [weight for weight in model.parameters() if weight.requires_grad]
    optimizer = bitsandbytes.optim.PagedAdamW8bit(weights, lr=LEARNING_RATE)
    steps = EPOCHS * math.ceil(len(lessons) / TOGETHER)
    schedule = get_cosine_schedule_with_warmup(optimizer, math.ceil(steps * 0.05), steps)
    _check(model, checks, log, 0)
    step = 0
    for epoch in range(1, EPOCHS + 1):
        order = random.sample(lessons, len(lessons))
        for start in range(0, len(order), TOGETHER):
            group = order[start:start + TOGETHER]
            total = 0.0
            for tokens in group:
                loss = _loss(model, tokens) / len(group)
                loss.backward()
                total += loss.item()
            change = torch.nn.utils.clip_grad_norm_(weights, 1.0)
            if not math.isfinite(total) or not change.isfinite():
                raise TrainingError("the training became unstable and was stopped")
            optimizer.step()
            schedule.step()
            optimizer.zero_grad()
            step += 1
            log({"loss": total, "graphics_memory_gb": torch.cuda.max_memory_reserved() / 2**30}, step)
            print(f"  step {step} of {steps}, loss {total:.3f}", flush=True)
        _check(model, checks, log, step)
        model.save_pretrained(folder)  # after every round, so a crash does not lose all of it


def _loss(model, tokens: Tokens) -> torch.Tensor:
    """How far the model is from the right answer. Only the answer counts, and only its words need the large last layer."""
    ids = torch.tensor([tokens.ids], device="cuda")
    logits = model(input_ids=ids, use_cache=False, logits_to_keep=tokens.answer_length + 1).logits
    return torch.nn.functional.cross_entropy(logits[0, :-1].float(), ids[0, -tokens.answer_length:])


def _check(model, checks: list[Tokens], log: Callable[[dict[str, float], int], None], step: int) -> None:
    if not checks:
        return
    model.eval()
    with torch.inference_mode():
        loss = sum(_loss(model, tokens).item() for tokens in checks) / len(checks)
    model.train()
    log({"held_out_loss": loss}, step)
    print(f"  loss on held out videos after step {step}: {loss:.3f}", flush=True)
