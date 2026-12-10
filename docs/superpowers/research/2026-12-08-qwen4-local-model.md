# A Qwen4 model for the 8 GiB llama-server: research notes

Outcome: on 2026-12-10 llama-server switched to Strata with ISTA-DASLab's Qwen4-35B-A3B GSQ-RCO IQ3_S and the Q8_0 n-gram table, in PR #2824.

Sources read on 2026-12-08:

- This repo at commit `eb07836`: `2-k3s/32.ai/README.md`, `2-k3s/32.ai/llama-server.yaml`, `2-k3s/32.ai/kustomization.yaml`, `images/llama-prism/Dockerfile`, `1-proxmox/shypowder/README.md` and `docs/superpowers/specs/2026-12-07-one-worker-per-host-design.md` (commit `d8bc049`).
- Hugging Face model API (`/api/models?search=...&sort=createdAt&direction=-1`, `/api/models/<repo>?blobs=true`) for file sizes. Repo revisions are listed in each section. Sizes are bytes / 10^9 ("GB") unless marked GiB.
- GGUF headers read with 1 to 16 MB HTTP range requests (no full downloads), parsed for `tokenizer.ggml.pre`, `expert_count` and per-tensor sizes.
- `Qwen/Qwen4-35B-A3B` at `c93e56b88723` (model card, `config.json`). `QW` = `https://huggingface.co/Qwen/Qwen4-35B-A3B`.
- QwenLM/Qwen4 GitHub at `a2d8b7b` (2026-12-04), `README.md`.
- Hugging Face blog `qwen4.md` (huggingface/blog commit `fd5da82`, 2026-12-04).
- huggingface/transformers PR #51678 "Add qwen4", merged 2026-12-03 as `e5f7ee3`.
- ggml-org/llama.cpp: PRs #27742, #31185, #33626, issues #33743, #33776, #33871, release `b12969` and `b13077`. `LC@<ref>/<path>` = `https://github.com/ggml-org/llama.cpp/blob/<ref>/<path>`.
- PrismML-Eng/llama.cpp: releases `prism-b12303-ba8becb` and `prism-b12335-2a9effa`, draft PR #518. `PF@<ref>/<path>` = `https://github.com/PrismML-Eng/llama.cpp/blob/<ref>/<path>`.
- prismml.com `/news` and `/news/bonsai-2-5-27b`; `prism-ml/Ternary-Bonsai-2.5-27B-GGUF` at `28a7093` (card and discussions #16, #37).
- TernaryNet/llama.cpp release `t-qwen4-v1-086ac61` (2026-12-08) and its `docs/t-qwen4.md`.
- Travellerr0x/qwen4-35b-8gb-vram at `8ff8187` (2026-12-04).
- Web search through SearXNG for news, Reddit and X. Anything found only there is marked unconfirmed.

Nothing was downloaded beyond GGUF headers, deployed or run. Every VRAM and RAM figure below is either quoted from a source or computed from the tensor sizes in the GGUF headers. None was measured on our card.

## Verdict

**There is no Bonsai for Qwen4 yet, and nothing gives the same fit on our node.** Qwen has released one open Qwen4 model, `Qwen4-35B-A3B`, a 35B MoE with a separate 20B n-gram table. A dense `Qwen4-27B` is referenced in transformers but has no public weights or date. PrismML has published no Qwen4 model. The only public sign of one is a draft PR in its llama.cpp fork that "prepares a Q1_0 experiment".

The smallest usable Qwen4 GGUFs (about 1.8 to 2.1 bits per weight) need 8.3 to 9.0 GB on the GPU before context, so on our card 10 to 13 of the 40 expert layers must run on the CPU. That fits the 8 GiB pod on paper, but `k3s-worker-64` has 2 vCPUs, 11 GiB RAM and an iSCSI disk. The n-gram table is read from disk on every token, and no one has measured this setup on hardware like ours. These 1-bit builds also keep less of their base model: UD-IQ1_S keeps about 82% of Qwen4-35B-A3B on a six-benchmark average, while Bonsai 2.5 keeps 90 to 99% of Qwen3.8-27B.

Update after the first pass: the strongest 8 GB reports come from the Strata engine (section 5), which this note first missed. Strata needs much more system RAM than `k3s-worker-64` has, so the verdict for that node stands.

Recommendation: keep Bonsai 2.5 27B. If we want to try Qwen4, run a scratch test of `barozp/Qwen4-29B-A3B-Pruned-GGUF` IQ1_M or `unsloth` UD-IQ1_S on stock llama.cpp `b12969` or later with `--n-cpu-moe`. Watch PrismML PR #518 and the Qwen HF org for a dense Qwen4-27B.

## Current setup (verified in the repo)

- llama-server runs `ghcr.io/spyrospsarras/llama-prism` at `prism-b12303-ba8becb` (`kustomization.yaml` L13-14, `images/llama-prism/Dockerfile` L10-11). It serves `Ternary-Bonsai-2.5-27B-PTQ1_0-mtp.gguf` as `qwen3.8-bonsai:27b` with `--ctx-size 94208`, `q4_0` K and V cache, `--parallel 1`, `--cache-ram 2048`, and a startup probe that sends `enable_thinking:false` (`llama-server.yaml`).
- The file is 6,232,818,944 bytes (HF `x-linked-size`). The card's "5.93 GB" is the weight size without the MTP head (`prism-ml/Ternary-Bonsai-2.5-27B-GGUF` card L41, L71). Base model `Qwen/Qwen3.8-27B`, GGUF arch `qwen35`.
- Pod limits: 8 GiB RAM, 4 CPU, one time-sliced GPU (`llama-server.yaml`). Measured: 94208 tokens used 7763 MiB of 8192 MiB with 115 MiB held elsewhere, and 98304 ran out of memory (`2-k3s/32.ai/README.md`, "Local model").
- The GPU is an RTX 2070 SUPER, Turing, 8 GB (`1-proxmox/shypowder/README.md` L8). The host is an i5-6600K with 4 cores and 32 GB (same file L7). `k3s-worker-64` is a VM with 2 cores, 11 GiB and a 200G disk on `ssd-raid`, "evanthoulaki 3 × 240 GB SATA SSD RAID 5 over iSCSI" (one-worker-per-host design, "Current state", checked 2026-12-07).
- The README's memory limits on this node add up to 16.5 GiB against 11 GiB of RAM, so memory is already overcommitted (`2-k3s/32.ai/README.md`, "Placement").

Bonsai 2.5's own numbers against FP16 Qwen3.8-27B, all in thinking mode at `xhigh`: tool calling 77.2 vs 77.7, agentic coding 54.2 vs 60.5 (90%), general capability 82.1 vs 84.3 (Bonsai card L209-253).

## 1. Qwen4 open-weight releases

- **Released.** The Qwen HF org has two Qwen4 repos, `Qwen/Qwen4-35B-A3B` and `Qwen/Qwen4-35B-A3B-FP8`, both created 2026-12-03 02:4x UTC (HF API, author `Qwen`, sorted by date). The `Qwen/qwen4` collection holds only those two (HF collections API). License Apache-2.0 (`QW` card front matter). QwenLM/Qwen4's news entry dates it 2026-12-04 (`README.md`, "News").
- **Size.** "35B with 3B activated, plus 20B n-gram embedding and 2B MTP", 40 layers, 256 experts with 8 routed plus 1 shared, 1,048,576-token native context (`QW` card, "Model Overview"). The BF16 safetensors total 113.7 GB (HF file sizes).
- **Architecture.** Three Gated DeltaNet layers, then one Qwen Sparse Attention (QSA) layer, repeated 10 times. QSA has 2 KV heads of dim 256 and a top-2048-token indexer (`QW` card; `config.json` `layer_types`, `num_key_value_heads: 2`, `head_dim: 256`). The n-gram table sits in layer 2. Each token reads 16 of its rows (HF blog L40).
- **Qwen3.8-Flash-Next is the architecture preview.** QwenLM calls it "an early preview of the architecture used in Qwen4": 125B main parameters, 51B n-gram embeddings, 6B active (QwenLM `README.md`, "Qwen3.8-Flash-Next"). It is far too large for us.
- **More Qwen4 sizes.** The model card says "the Qwen4 open model series is now on its way" with no sizes or dates (`QW` card, intro). The QwenLM README names no other sizes either.
- **Dense Qwen4-27B.** transformers PR #51678 (merged 2026-12-03) adds a dense `Qwen4` class alongside `Qwen4Moe`. Its doc page uses `checkpoint = "Qwen/Qwen4-27B"` and describes "a dense SwiGLU feed-forward network" (`docs/source/en/model_doc/qwen4.md` at `e5f7ee3`). llama.cpp #33626 also added a dense FFN path (`n_expert == 0`) and the `Qwen4ForCausalLM` class name (`src/models/qwen4exp.cpp`, `conversion/qwen4exp.py` diff). `huggingface.co/api/models/Qwen/Qwen4-27B` returns 401, which HF returns for both private and missing repos, so I cannot tell which. Treat a 27B as expected, but undated.
- **Unconfirmed, secondary only.** A Qwen4-27B was named at Apsara on 2026-09-22 (yottalabs.ai, a YouTube description). Qwen4-Max went GA on 2026-11-16 with a promise of smaller open Qwen4 models and no date (cellcog.ai, qdna.fr, modelfit.io). The qwen.ai blog renders client-side, so I could not read the primary text.
- **Fake or placeholder "Qwen4-27B" repos.** `pirahansiah/Qwen4-27B-1bit-GGUF` says in its card that it is a "reserved placeholder" with no weights. `Chungulus/Qwen4-27B-GGUF` (2026-11-09) contains only a README. `gxunda/Qwen4-27B-Upcycle-PLE` declares `Qwen/Qwen3.8-27B` as base (HF API `cardData.base_model`). `yanauto/Qwen4-27B-A3B-Heretic-REAP-GGUF` is an expert-pruned 35B-A3B fine-tune at 27 to 29 GB.

## 2. llama.cpp support

- **Stock.** The `qwen4exp` architecture landed with Qwen3.8-Flash-Next in #27742 (merged 2026-08-27). Qwen4 itself is #33626, "model: qwen4", merged 2026-12-03 18:18 UTC as `74e7f44`. It adds the `qwen4` pre-tokenizer, the 40-layer type, the dense FFN path, the chat template and `reasoning_effort: "off"` handling. The first release at that commit is **`b12969`** (2026-12-03 19:27 UTC; GitHub releases API). ISTA-DASLab and anik-jha both name #33626 as the requirement.
- **Separate n-gram file.** #31185 (merged 2026-11-09) added `--shard`, and `--ple` is an alias for it (`LC@b13077/common/arg.cpp` L3052-3054). `--cpu-moe` and `--n-cpu-moe N`, which "keep the Mixture of Experts (MoE) weights of the first N layers in the CPU", are in stock (`arg.cpp` L2747, L2754-2762).
- **Every published Qwen4 GGUF needs #33626.** The unsloth and ISTA files both carry `tokenizer.ggml.pre = qwen4` (GGUF header range reads), and llama.cpp throws `unknown pre-tokenizer type` for unknown values (`LC@b13077/src/llama-vocab.cpp` L2787).
- **PrismML fork.** The latest release `prism-b12335-2a9effa` (2026-12-08) contains #27742 but neither #33626 nor #31185. GitHub compare reports it as "diverged, behind 1080" from `74e7f44` and "behind 344" from `5f490d7`. Its `llama-vocab.cpp` has `qwen35` but no `qwen4` (`PF@2a9effa/src/llama-vocab.cpp` L2576), and `common/arg.cpp` has `--n-cpu-moe` but no `--ple`. So **our current image cannot load any Qwen4 GGUF**. I inferred this from source and did not test it.
- **PrismML port.** Draft PR #518, "model: port upstream Qwen4 checkpoint support", was opened 2026-12-04 by `bri-prism` (association COLLABORATOR). The body says: "This prepares a Q1_0 experiment; no quantized checkpoint or quality/speed result is included", and "Draft pending real-checkpoint conversion, model load/inference". It has no comments or reviews.
- **Open issues that affect us.**
  - #33776: on CUDA, QSA decode takes the sparse path only with an f16 cache. With `-ctk q4_0` every QSA layer scans the whole cache. Measured on a 5090 laptop: 127 tok/s at 4K, 59.8 at 128K, 37.7 at 256K.
  - #33871: CUDA illegal memory access on a ~20K-token prefill with `-fa on` and `-ncmoe 30`, on Windows. It passed `compute-sanitizer` on Linux.
  - #33743: `reasoning_effort: "off"` alone returns HTTP 500. `enable_thinking: false` alone works, which is what our startup probe sends.
- **Turing.** Stock CUDA 12.8 Linux releases exist (`llama-b13077-bin-ubuntu-cuda-12.8-x64.tar.gz`). They build Turing only as `75-virtual` PTX (`LC@b13077/ggml/src/ggml-cuda/CMakeLists.txt` L48), so the driver JIT-compiles kernels on first load. I found no Qwen4 report on a Turing card.

## 3. How Qwen4 uses memory, and what that means on our node

- **Three parts.** Every GGUF splits into the backbone (file 1), the n-gram table (file 2, loaded with `--ple` or by split name) and an optional MTP layer. llama.cpp keeps `token_embd` and the n-gram table on the CPU at any `-ngl`, and the table "stays on the SSD, memory-mapped from its file, and only the rows a token needs are read" (ISTA card, "Token embedding and n-gram table"). Table sizes: BF16 40.96 GB, Q8_0 21.76, Q5_1 15.36, IQ4_NL 11.52 (unsloth, jakeatx), Q2_0 5.77 (barozp), Q1_0 2.88 (Jakevin).
- **KV cache is small.** Only the 10 QSA layers keep a cache that grows with context; the 30 DeltaNet layers keep a fixed-size state. The QSA cache is 2 heads × 256 dims for K and V, plus the indexer cache. That is about 12,800 values per token. Estimated per 1K tokens: about 7 MiB at q4_0, 13 MiB at q8_0 and 25 MiB at f16. This matches two measurements:
  - barozp: 9,106 MiB at 16K vs 9,350 MiB at 32K with q8_0, and 9,284 MiB at 16K with f16 (card, "Which GPU?").
  - Travellerr0x: a q4_0 cache to 524,288 tokens on an 8 GB card (README L27, L167-168).

  At 94,208 tokens, q4_0 needs about 0.65 GiB and f16 about 2.3 GiB. Context is cheap. The expert weights are the problem.
- **Fixed GPU overhead.** barozp's measured peak minus its GPU weights and KV leaves about 0.9 GiB for the CUDA context and compute buffers. anik-jha's numbers give about 0.45 GiB. Below I assume 0.9 GiB. With 7,900 MiB usable (our measured ceiling) and a q4_0 cache, that leaves about **6.6 GB for weights at 94K context**, 6.4 GB at 128K and 5.4 GB at 256K.
- **Expert offload.** Each of the 40 layers holds roughly 0.14 to 0.25 GB of routed experts, depending on the quant (GGUF header sums below). `--n-cpu-moe N` moves N layers' experts into RAM. Every token then reads 8 experts per offloaded layer on the CPU, about 5.8 MB per layer at UD-IQ1_S's ~1.84 bits. At 13 layers that is about 75 MB per token, on 2 Skylake vCPUs shared with Jellyfin and Open WebUI.
- **RAM against the 8 GiB pod limit.** The pod holds:
  - CPU experts: 1.7 to 2.4 GB for the top candidates.
  - `token_embd`: 0.29 GB, or 1.02 GB in ISTA's BF16 builds.
  - Runtime: barozp measured 890 MiB anonymous RSS.
  - `--cache-ram`: 2048 MiB today.
  - The table's page cache. It is reclaimable, but it counts against the cgroup.

  That is roughly 3.5 to 4.5 GiB before the table, which leaves 3.5 to 4.5 GiB of cache for an 11.52 GB table. Only the Q1_0 (2.88 GB) or most of the Q2_0 (5.77 GB) table would stay cached. The rest is read from the iSCSI RAID 5 on demand.
- **Load peak.** barozp measured a peak RSS of 8,994 MiB while loading the 9.03 GB file, because "the backbone is staged through RAM on its way to the GPU". If those pages are file-backed (mmap) the cgroup can reclaim them. If they are anonymous, loading could hit the 8 GiB limit. Not tested.
- **Real 8 GB reports.** Travellerr0x runs UD-IQ4_XS on an 8 GB RTX 5060 Ti with 32 GB DDR5 and 7 to 8 pinned cores. Stock `-cmoe` gave 36 tok/s at 32K, and tuning reached 79 tok/s at 128K. The same author warns: "16 GB RAM: cannot keep the ~15.5 GiB routed experts resident → heavy NVMe paging (single-digit tok/s)" (README L84, L180-186). That setup has 3 to 4 times our cores, DDR5 instead of our DDR4 and a local NVMe. It is not a proxy for our node.

## 4. Candidates

Sizes come from the HF API at the listed revision. "GPU weights" is the file minus `token_embd` and the MTP layer, from the GGUF header tensor sums. "Offload at 94K" is my estimate of `--n-cpu-moe` for a q4_0 cache at 94,208 tokens under the budget above.

### C1. barozp/Qwen4-29B-A3B-Pruned-GGUF, IQ1_M

- Repo `barozp/Qwen4-29B-A3B-Pruned-GGUF` at `02546fe`, created 2026-12-05. Apache-2.0.
- Files: `Qwen4-29B-A3B-Pruned-IQ1_M.gguf` 9.03 GB, plus `engram/Qwen4-35B-A3B-engram-Q2_0.gguf_file` 5.77 GB or the `-IQ4_NL` table at 11.52 GB.
- Base: Qwen4-35B-A3B with 205 of 256 experts kept per layer (`expert_count = 205` in the header), cut from unsloth's quants.
- Runtime: stock llama.cpp with #33626 and `--ple`. The author measured with commit `017c3a785`.
- Fit: GPU weights about 8.33 GB. The author measured a 9,106 MiB peak at 16K with q8_0 on a 10 GB class card. On our card that means about `--n-cpu-moe 10` at 94K (about 1.7 GB of experts in RAM), or about 18 layers at 256K.
- Quality, from the card:
  - Expert removal alone, at Q8_0: MMLU-Pro 95.5% of the original, GSM8K 99.8%, IFEval 100%, code 99.1%.
  - The IQ1_M file: MMLU-Pro 71.40 against 79.33 for the full model, and against 72.37 for UD-IQ1_S, which the author calls "statistically indistinguishable".
  - Q2_0 table: KLD 0.057 against 0.023 for IQ4_NL, wikitext only.
- Why first: it needs the least CPU offload of the stock-loadable files with measured quality, and it ships the small Q2_0 table that mostly fits our page cache.

### C2. unsloth/Qwen4-35B-A3B-GGUF, UD-IQ1_S

- Repo `unsloth/Qwen4-35B-A3B-GGUF` at `252c8a4`, created 2026-12-03. Apache-2.0. Arch `qwen4exp`.
- Files: `UD-IQ1_S/Qwen4-35B-A3B-UD-IQ1_S-00001-of-00002.gguf` 9.75 GB plus `-00002` (IQ4_NL table) 11.52 GB. `engram/` also offers Q5_1 15.36 and Q8_0 21.76. UD-IQ1_M is 10.83 + 11.52.
- Runtime: stock `b12969`+.
- Fit: GPU weights about 8.99 GB, routed experts about 0.185 GB per layer. That means about `--n-cpu-moe 13` at 94K (2.4 GB of experts in RAM), or about 20 at 256K. barozp measured a 9,706 MiB peak at 16K q8_0 for this file.
- Quality: TernaryNet's six-benchmark average is 71.1 for UD-IQ1_S against 86.2 for the original, 82%, or 63.8 vs 80.9 at a 32K output limit (TernaryNet card, "Accuracy"). That comparison was published by a competitor. On barozp's 3,000-item MMLU-Pro screen it scored 72.37 against 79.33.
- Note: the most-downloaded Qwen4 GGUF (17.0M downloads). Unsloth's own guide starts 24 GB cards at UD-IQ4_XS (unsloth.ai docs, via search snippet, unconfirmed).

### C3. TernaryNet/T-Qwen4-35B-A3B-GGUF, ternary experts

- Repo `TernaryNet/T-Qwen4-35B-A3B-GGUF` at `9ec98d4`, created 2026-12-08. Apache-2.0. 3 downloads at read time.
- Files: `T-Qwen4-35B-A3B-00001-of-00002.gguf` 10.14 GB, `-00002` 21.76 GB (Q8_0 table).
- Format: routed experts mostly ternary `T3_2` (1.69 bits) and five-level `P5_1`. Core weights 9.21 GB at 2.10 bits per weight (card, "What is in the file"). This is the closest thing to a ternary "Bonsai" for Qwen4, and it is not from PrismML.
- Runtime: the **TernaryNet/llama.cpp fork**, branch `qwen4`, release `t-qwen4-v1-086ac61` published 2026-12-08, source only, no binaries. "Stock llama.cpp cannot load it." The fork has CPU, CUDA and Metal kernels for the new types (`docs/t-qwen4.md` L28-32). It was tested on RTX PRO 6000, H100 and L40S, not Turing.
- Fit: "GPU memory is about 10.5 GiB with a 16k context". The card asks for about 32 GB of free host RAM for the Q8_0 table. On our card that means about 3 to 4 GB of experts on the CPU through fork kernels that nobody has benchmarked on a CPU.
- Quality: 77.1 vs 86.2 for the original, 89%, against 71.1 for UD-IQ1_S, on the same harness. Measured by the publisher.
- Provenance: the fork was created 2026-12-03. The org has no stars and no history that I found. The fork reuses a `prism.hadamard.version` GGUF key. I found nothing that ties TernaryNet to PrismML.

### C4. ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF, IQ2_S

- Repo at `5ad37d0`, created 2026-12-05. Apache-2.0. 952K downloads.
- Files: `Qwen4-35B-A3B-GSQ-RCO-IQ2_S-00001-of-00002.gguf` 13.39 GB, plus `ngram/Qwen4-35B-A3B-ngram-Q8_0.gguf` 21.76 or BF16 40.96. Any IQ4_NL or Q2_0 table should load through `--ple`, but ISTA has not tested that.
- Runtime: stock with #33626 (card, "Usage").
- Quality: the best measured. 95.3% of base task average at 2.75 bits per weight. IQ3_XXS (15.54 GB) reaches 100.2%.
- Fit: GPU weights 11.88 GB per the card. On our card that is about `--n-cpu-moe 21`: 5.3 GB of experts plus the 1.02 GB BF16 `token_embd` in RAM. That does not fit the 8 GiB pod with any useful table cache, and it would leave little of the node's 11 GiB.

### C5. Jakevin/Qwen4-35B-A3B-12GB-IQ2XXS-192E-GGUF

- Repo at `389113c`, created 2026-12-07. Apache-2.0.
- Files: `...-Multi-00001-of-00002.gguf` 8.15 GB plus `-00002` 2.88 GB, a Q1_0 n-gram table.
- Base: 192 of 256 experts per layer, IQ2_XXS experts, no MTP and no vision.
- Runtime: stock `b12973`+ (card).
- Fit: GPU weights about 7.85 GB, so about `--n-cpu-moe 8`. The whole 2.88 GB table fits in page cache.
- Quality: the weak point. Mean KL 0.62 against Q8_0 and top-1 agreement 70.2%. The card calls it "aggressive extreme-compression".

### C6. anik-jha/Qwen4-35B-A3B-10GB-GGUF, REAP coding build

- Repo at `141abb0`, created 2026-12-05. Apache-2.0.
- Files: `Qwen4-35B-A3B-10GB-REAP25-UD-Q4_K_XL.gguf` 8.19 GB, the adapter `recovery-adapter/...-adapter.gguf` 0.65 GB (required), and the IQ4_NL table 11.52 GB.
- Base: 66 experts per layer, about a quarter of 256, with a LoRA trained to recover.
- Runtime: stock, checked at `a274a3948`.
- Fit: 8.8 GiB at 32K q8_0 as measured by the author, so about `--n-cpu-moe 14` for us.
- Limits: built and scored for coding only. It needs `--presence-penalty 1.5 --repeat-last-n 20480` and a client-side `redraw.py` against loops. That does not suit Open WebUI or Paperless-gpt.

### C7. Poindexter-Labs/Qwen4-35B-A3B-Lite

- Repo at `5304835`, created 2026-12-04. Apache-2.0.
- File: one 15.98 GB GGUF with a Q2_0 table embedded, 224 experts, UD-IQ2_XXS, plus a required 6 MB AntiLoop adapter. barozp puts the backbone at 10.21 GB.
- Runtime: upstream `72a780e` with an optional CUDA patch.
- Fit: about 3.3 GB of experts on the CPU for us. The card shows AIME and GPQA close to UD-IQ2_XXS.

### Excluded

- `jakeatx/Qwen4-35B-A3B-ATX-8GB-2.9bpw-GGUF` (12.93 GB). The name says 8 GB, but it needs the llamAmpere fork and "Ampere (RTX 30-series) quantization formats". It also asks for at least 12.93 GB of free system RAM. Our card is Turing.
- `BroomAI/Qwen4-35B-A3B-1.58-Bitnet-CPU`: a 10.55 GB `.broom` file for its own CPU runtime, not GGUF.
- `WaveCut/...-NInfer-v3`: `.ninfer` files for another engine.
- `bonsaiai/Qwen4-35B-A3B`: AMD NPU and CoreAI bundles. Not related to PrismML as far as I found.
- `dschauhan08/qwen4-35b-a3b-bonsai`: a raw dump of per-tensor `.ptq1_0.bin` experts with FP16 core shards. No GGUF, no card license, 0 downloads.
- REAP and pruned repos with no build small enough for us: `MubitLabs/...REAP-25pct/50pct` (safetensors), `g3ortega/...REAP192-GGUF` (15.35 GB and up), `yanauto/Qwen4-27B-A3B-Heretic-REAP-GGUF` (27 GB and up).
- Distills such as `rico03/...-Claude-Opus-Reasoning-Distilled-GGUF` and `banyohavlusu23/...-Distilled-GGUF` are fine-tunes of the same 35B-A3B. They are no smaller.

### PrismML

- prism-ml's HF org has no Qwen4 or Qwen3.8-Flash-Next model. The newest are `Ternary-Bonsai-2.5-27B-GGUF` and `-mlx-2bit` from 2026-11-24 (HF API, author `prism-ml`).
- prismml.com/news lists nothing after the 2026-11-24 Bonsai 2.5 launch. The launch post does not mention Qwen4.
- On the Bonsai 2.5 repo, discussion #37 "Can do qwen4 35B A3B pls" (2026-12-05) has 12 "+1" replies and no PrismML reply. In #16, a user (not PrismML) notes that "ternary quantization of MoE models seems to be a considerably more challenging research problem".
- The fork's draft PR #518 is the only PrismML-side Qwen4 activity (section 2). I found no PrismML post about Qwen4 on X or Reddit through search.

## 5. Strata engine

Sources: `Niko1221/Strata` at `3c18849` (2026-12-08), release `v0.2.29`, `strata-engine/Qwen4-35B-A3B-Strata` card, GitHub issue #7953, and our node object read with `kubectl get node k3s-worker-64`.

- **What it is.** An MIT-licensed C++ engine built on llama.cpp and ggml, with 57.6K GitHub stars. It runs large MoE models by putting the most-used experts in VRAM, all experts in pinned RAM where the CPU computes the ones the card lacks, and the n-gram table on the SSD (`docs/HOW_IT_WORKS.md` L15-30). Qwen4 needs Strata 0.2.26 or newer (model card).
- **The reported setup.** Strata runs ISTA-DASLab's `GSQ-RCO-IQ2_S`, `IQ3_XXS` and `IQ3_S` GGUFs (`docs/QWEN4_35B.md` section 14). IQ3_S is 16.61 GB at 3.50 bits per weight. The phrase "prompt reading ... tok/s" comes from Strata's terminal stats (`terminal/strata_cli/render.py` L624). The tweet does not give the poster's RAM or CPU.
- **Its own packs.** Compact 11.49 GB, Balanced 22.64 GB, Ultra 28.08 GB, plus the 11.52 GB table. Each pack's top-1 match with BF16 on 36 prompts: 89.3%, 96.8% and 97.6% (model card). "Every pack starts on a graphics card with 6 GB."
- **Fits our card and stack.** It supports RTX 20 (Turing) with the ready-made engine (`docs/OLDER_GPUS.md` L28). The `cuda13` image `ghcr.io/niko1221/strata` needs NVIDIA driver 580 or newer, and `cuda12` needs 575 (`docs/DOCKER.md` L20-21). It serves an OpenAI-compatible API at `/v1` with an API key (`docs/DOCKER.md` L210). I did not check our node's driver version; the node has no driver label.
- **Does not fit our RAM.** The documented rule, written for Qwen3.8-Flash-Next: RAM must hold the experts plus about 10 GB (`docs/MODELS.md` L64-66). In low-RAM mode Strata maps experts from the files, but "with a small card most experts come from the SSD and it is much slower" (same file L81-84). `k3s-worker-64` reports 2 CPUs and 11,216,712 KiB (10.7 GiB) of memory, and llama-server's pod limit is 8 GiB. Even the Compact pack's experts would not stay in RAM next to the system, so they would be read from the iSCSI disk and computed on 2 vCPUs.
- **Counter-example.** Issue #7953 (open): a 16 GB RTX 3070 Ti with 24 GB single-channel RAM got about 10 tok/s on Balanced at 128K, while llama.cpp got 48 to 63 tok/s on that machine. Speed depends heavily on RAM and how many experts fit on the card.
- **Where it would work.** A host with 32 GB or more of free RAM and a few fast cores next to the 8 GB card. shypowder has 32 GB and 4 cores, but it also runs VMs 1041 and 1042 on `local-hdd` (one-worker-per-host design L73), and on 2026-12-07 it had 19 of 31 GB in use with worker-64 at 11 GiB (same file L38). That leaves about 12 GB to add to worker-64, so about 21 to 23 GiB in total, unless 1041 or 1042 moves to another host. Not measured.

## Ranked comparison against the current setup

| Rank | Option | Download | Runtime | GPU weights if fully on GPU | Offload at 94K, q4_0 (est.) | Quality evidence | Fit on our node |
|---|---|---|---|---|---|---|---|
| 0 | **Bonsai 2.5 27B PTQ1_0-mtp (current)** | 6.23 GB | PrismML fork | fits, 94,208 ctx measured | none | 90 to 99% of Qwen3.8-27B (publisher) | Measured, running |
| 1 | C1 barozp 29B IQ1_M + Q2_0 table | 9.03 + 5.77 GB | stock `b12969`+ | ~8.3 GB | ~10 layers, ~1.7 GB RAM | MMLU-Pro 71.4 vs 79.3 full (90%) | Plausible. CPU speed and iSCSI table reads unknown |
| 2 | C2 unsloth UD-IQ1_S + IQ4_NL table | 9.75 + 11.52 GB | stock `b12969`+ | ~9.0 GB | ~13 layers, ~2.4 GB RAM | 6-bench avg 82% of base (third party) | Plausible. More CPU work, table mostly uncached |
| 3 | C3 TernaryNet T-Qwen4 | 10.14 + 21.76 GB | TernaryNet fork, source only | ~10.5 GiB at 16K | ~3 to 4 GB on CPU, untested | 89% of base (publisher) | Unproven fork, Turing and CPU paths untested |
| 4 | C4 ISTA GSQ-RCO IQ2_S | 13.39 + 21.76 GB | stock | 11.88 GB | ~21 layers, ~5.3 GB + 1.0 GB embd | 95.3% of base (publisher) | Exceeds the 8 GiB pod in practice |
| 5 | C5 Jakevin 192E IQ2_XXS | 8.15 + 2.88 GB | stock `b12973`+ | ~7.85 GB | ~8 layers | KL 0.62, top-1 70% | Fits best, quality too low |
| 6 | C6 anik-jha REAP25 | 8.19 + 0.65 + 11.52 GB | stock | ~8.5 GB with adapter | ~14 layers | Coding only | Wrong workload |
| 7 | C7 Poindexter Lite | 15.98 GB | stock, optional patch | ~9.9 GB | ~3.3 GB on CPU | Near UD-IQ2_XXS | Too much offload |

None of the Qwen4 options can use our current image, since `prism-b12335` lacks #33626. Any of them means switching `images/llama-prism` to a stock `ggml-org/llama.cpp` CUDA release. Bonsai's PTQ1_0 file does not run on stock, so switching drops Bonsai. Its `Q2_0` file (7.67 GB) does run on stock (Bonsai card L368).

## Open questions

- Q1: Decode and prefill speed of a Qwen4 1-bit build with 10 to 13 expert layers on 2 Skylake vCPUs. I found no measurement on comparable hardware. Measure it in a scratch pod before deciding.
- Q2: How fast the iSCSI RAID 5 serves the n-gram table's random row reads, especially during a 90K-token prefill. That prefill makes about 1.4M row lookups. Open PR #33976 ("cache hot PLE rows in RAM") may help later.
- Q3: Whether loading a 9 GB backbone peaks above the 8 GiB pod limit (barozp measured 8,994 MiB peak RSS).
- Q4: Whether Qwen4's CUDA kernels, including the QSA sparse path from #28770, run well on Turing through `75-virtual` PTX, and how long the first JIT compile takes in a pod with no persistent CUDA cache.
- Q5: q4_0 vs f16 cache. q4_0 makes QSA decode dense and slower with context (#33776). f16 keeps the sparse path but costs about 1.7 GiB more at 94K, roughly 9 more offloaded layers.
- Q6: How Qwen4-35B-A3B at full precision compares with Qwen3.8-27B on one harness. Qwen's chart is an image, and Bonsai's and ISTA's tables use different harnesses (Terminal-Bench 2.1: 70.8 for Qwen3.8-27B FP16 in PrismML's table, 61.8 for Qwen4-35B-A3B BF16 in ISTA's). I could not settle whether a 1-bit Qwen4 beats Bonsai 2.5 for our workloads.
- Q7: When, and whether, `Qwen/Qwen4-27B` ships. A dense 27B Qwen4 would be the direct input for a PrismML-style ternary model, and PR #518 already ports dense loading. No date is public.
- Q8: Free space on `/srv/llama-server` and current free RAM on `k3s-worker-64`. I did not touch the cluster.
- Q9: NVIDIA driver version on `k3s-worker-64`, which decides between Strata's `cuda13` and `cuda12` images.
