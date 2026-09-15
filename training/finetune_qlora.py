"""QLoRA fine-tune of Qwen2.5-7B-Instruct on IncidentGPT's own
accumulated trial data -- run on a rented cloud GPU, per training/README.md.

Does NOT run on the machine that hosts the rest of this project. It
needs its own CUDA-matched environment (see requirements.txt) that has
nothing in common with the CPU-only apps/core, apps/watcher,
apps/evaluation packages, and it needs a real GPU with enough VRAM for
a 7B QLoRA fine-tune (16GB+ recommended) -- more than the 8GB RTX 4070
this project otherwise runs on, which is why training happens here and
inference happens back on that machine, via Ollama, after this script
finishes.

Every API call here was verified against Unsloth's own current
documentation (not recalled from training data, which drifts) at the
time this was written -- if any of it errors on your instance, that is
the first thing to re-check, not a bug in the training data.
"""
from __future__ import annotations

import argparse
import json
import pathlib

from datasets import Dataset
from trl import SFTConfig, SFTTrainer
from unsloth import FastLanguageModel
from unsloth.chat_templates import get_chat_template

# unsloth's pre-quantized weights download faster and load straight
# into 4-bit -- no separate quantization step needed at load time.
BASE_MODEL = "unsloth/Qwen2.5-7B-Instruct-bnb-4bit"
MAX_SEQ_LENGTH = 4096  # evidence summaries + hypothesis tables run long; short truncates real evidence.


def load_dataset(path: pathlib.Path) -> Dataset:
    examples = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return Dataset.from_list([{"messages": example["messages"]} for example in examples])


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--dataset",
        type=pathlib.Path,
        default=pathlib.Path("reasoning_finetune.jsonl"),
        help="Output of `python -m evaluation.training.export`, copied onto this instance.",
    )
    parser.add_argument("--output-dir", type=pathlib.Path, default=pathlib.Path("outputs"))
    parser.add_argument("--gguf-dir", type=pathlib.Path, default=pathlib.Path("gguf-out"))
    parser.add_argument(
        "--epochs",
        type=float,
        default=3.0,
        help="Default of 3 is already generous for a dataset this small (see README's "
        "'a caution on dataset size') -- raising it is more likely to overfit than to help.",
    )
    args = parser.parse_args()

    dataset = load_dataset(args.dataset)
    print(f"loaded {len(dataset)} training examples from {args.dataset}")
    if len(dataset) < 30:
        print(
            "WARNING: fewer than 30 examples. A LoRA fine-tune will run and probably "
            "shift the model's tone/format, but treat any accuracy claim from a set "
            "this size as anecdotal, not evidence -- see README."
        )

    model, tokenizer = FastLanguageModel.from_pretrained(
        model_name=BASE_MODEL,
        max_seq_length=MAX_SEQ_LENGTH,
        load_in_4bit=True,
    )

    model = FastLanguageModel.get_peft_model(
        model,
        r=16,
        target_modules=[
            "q_proj", "k_proj", "v_proj", "o_proj",
            "gate_proj", "up_proj", "down_proj",
        ],
        lora_alpha=16,
        lora_dropout=0,
        bias="none",
        use_gradient_checkpointing="unsloth",
        random_state=3407,
        max_seq_length=MAX_SEQ_LENGTH,
    )

    tokenizer = get_chat_template(tokenizer, chat_template="qwen-2.5")

    def formatting_prompts_func(examples):
        texts = [
            tokenizer.apply_chat_template(convo, tokenize=False, add_generation_prompt=False)
            for convo in examples["messages"]
        ]
        return {"text": texts}

    dataset = dataset.map(formatting_prompts_func, batched=True)

    trainer = SFTTrainer(
        model=model,
        train_dataset=dataset,
        tokenizer=tokenizer,
        args=SFTConfig(
            max_seq_length=MAX_SEQ_LENGTH,
            per_device_train_batch_size=1,
            gradient_accumulation_steps=4,
            warmup_steps=5,
            num_train_epochs=args.epochs,
            learning_rate=2e-4,
            logging_steps=1,
            output_dir=str(args.output_dir),
            optim="adamw_8bit",
            seed=3407,
            dataset_num_proc=1,
        ),
    )

    trainer.train()

    # GGUF, quantized, is what Ollama actually loads (see
    # training/Modelfile.template and README step 4) -- this is the
    # one artifact worth copying back off this instance.
    args.gguf_dir.mkdir(parents=True, exist_ok=True)
    model.save_pretrained_gguf(str(args.gguf_dir), tokenizer, quantization_method="q4_k_m")
    print(f"wrote GGUF output to {args.gguf_dir} -- copy this directory back to your laptop")


if __name__ == "__main__":
    main()
