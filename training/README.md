# Fine-tuning the LLM reasoning stage

Two machines, two jobs: train on a rented cloud GPU (this project's
laptop GPU, an 8GB RTX 4070, is too small for a real QLoRA fine-tune of
a 7B model), then bring the result back and serve it locally via
Ollama for zero-cost inference. Nothing in this directory runs on the
machine that hosts the rest of IncidentGPT.

## What you need to do yourself

I can't do these three things for you -- they need your own account
and payment, which is outside what I'll do without you present:

1. **Create an account with a GPU rental provider.** RunPod, Lambda
   Labs, and Vast.ai are all reasonable, pay-as-you-go choices; RunPod
   has the most turnkey "PyTorch + CUDA" community templates.
2. **Add a payment method and rent one GPU instance.** A single 16GB+
   card (RTX 4090, A10, A100 40GB) is enough for a 7B QLoRA fine-tune.
   Expect this to run for well under an hour on this dataset's size
   (below), so even an hourly-billed instance costs very little --
   but that's a real cost, on your card, that I have no way to see or
   cap from here.
3. **Actually run the training job and pay for the GPU-hours it uses.**

Everything else -- the dataset, the script, the exact commands -- is
ready below.

## A caution on dataset size, upfront

`apps/evaluation/datasets/reasoning_finetune.jsonl` currently holds
**47 real examples** (36 confirmed diagnoses across memory_exhaustion,
network_latency, dependency_outage and failed_deployment; 9 negative
controls; 2 unknown-fault propose_new cases -- zero cpu_throttling,
simply because no recorded trial for it had usable evidence to cite).
That is a small fine-tuning set by any normal standard. Realistic
expectations:

- The fine-tune will very likely shift the model's *tone and format*
  toward this project's own phrasing and citation style -- that's the
  easy part of what fine-tuning does.
- It is much less likely to meaningfully improve *diagnostic accuracy*
  over the already-strong base model (`qwen2.5:7b-instruct`, already
  verified live in this session to reach correct, grounded diagnoses
  zero-shot). 47 examples is not enough to teach new judgment, only to
  nudge style.
- Treat any before/after accuracy comparison from this fine-tune as
  anecdotal. A defensible claim needs the same held-out-by-condition
  discipline `docs/experiments/evaluation-validity.md` already applies
  to everything else in this project, and this dataset is too small to
  support a real held-out split on top of that.
- The dataset will keep growing as more trials run
  (`evaluation.cli run`, or replaying more categories) -- re-export
  and re-train later is exactly as easy as this first run.

If you'd rather wait for more data before spending anything on this,
that's a reasonable call too -- nothing here expires.

## 1. Export the dataset (already done once, free, local)

```bash
cd Z:\IncidentGPT
.venv/Scripts/python -c "
from evaluation.training import export
examples = export.export_dataset('apps/evaluation/trials', 'datasets/snapshots')
export.write_dataset(examples, 'apps/evaluation/datasets/reasoning_finetune.jsonl')
print(f'wrote {len(examples)} examples')
"
```

Re-run this any time `apps/evaluation/trials/` gains new records (a
new live trial, or `evaluation.cli replay` against more snapshots) to
pick up the larger set before your next training run.

## 2. Get the dataset onto your cloud instance

Whatever the provider's own file-transfer method is (`scp`, a Jupyter
upload, RunPod's file browser) -- copy just the one file:

```
apps/evaluation/datasets/reasoning_finetune.jsonl
```

## 3. Set up the training environment and run it

On the cloud instance, in a fresh environment (do not reuse this
project's own `.venv` -- see `requirements.txt`'s own note on why):

```bash
pip install -r requirements.txt   # from this training/ directory
python finetune_qlora.py --dataset reasoning_finetune.jsonl
```

Defaults: `unsloth/Qwen2.5-7B-Instruct-bnb-4bit` base model (the same
family already verified working locally), rank-16 LoRA, 3 epochs
(already generous for 47 examples -- see the caution above), 4-bit
QLoRA. Override any of it with `--epochs`, `--output-dir`,
`--gguf-dir` -- run `python finetune_qlora.py --help`.

It ends by writing a quantized GGUF file to `gguf-out/` (Q4_K_M, the
same quantization level `qwen2.5:7b-instruct` already runs at
locally, for a fair comparison and consistent VRAM use).

## 4. Bring the GGUF back and serve it locally

Copy the whole `gguf-out/` directory back to this machine, then:

```bash
cp training/Modelfile.template gguf-out/Modelfile
cd gguf-out
ollama create incidentgpt-reasoner -f Modelfile
ollama run incidentgpt-reasoner "test prompt"   # sanity check it loads and responds
```

## 5. Point IncidentGPT at it

`OllamaProvider` already takes any model tag:

```python
from incidentgpt.reasoning.provider import OllamaProvider
from incidentgpt.reasoning.engine import ReasoningEngine

engine = ReasoningEngine(OllamaProvider(model="incidentgpt-reasoner"))
```

Or, for the evaluation harness's replay/ablation runs:

```bash
python -m evaluation.cli replay llm_only --provider ollama --ollama-model incidentgpt-reasoner
```

Compare its trial records against the base model's own
`--ollama-model qwen2.5:7b-instruct` run (same command, different
model tag) to see whether the fine-tune actually helped -- keeping in
mind the dataset-size caution above before drawing a conclusion from
that comparison.
