"""Build stage only: fetch the pinned models and convert them to CTranslate2 int8.

Writes /models/<lang>/ (model.bin + vocabulary) and /models/<lang>/tok (tokenizer).
Old pickle checkpoints are loaded here, from a pinned commit of an official
Helsinki-NLP repo, and never at runtime.
"""
import json
import os
import subprocess

from huggingface_hub import snapshot_download

# repo, commit (move both together; see README)
MODELS = {
    "el": ("Helsinki-NLP/opus-mt-tc-big-en-el", "bb9aa4d8929451dd2396f399f7aa184c788d565b"),
    "ru": ("Helsinki-NLP/opus-mt-en-ru", "bb09c99d180016eac6819df3dae68edb1690fdee"),
}


def to_safetensors(raw):
    """transformers 5 refuses pre-1.6 pickles, so re-save them as safetensors."""
    import torch
    from safetensors.torch import save_file

    for f in sorted(os.listdir(raw)):
        if f.startswith("pytorch_model") and f.endswith(".bin"):
            sd = torch.load(f"{raw}/{f}", map_location="cpu", weights_only=False)
            new = f.replace("pytorch_model", "model").replace(".bin", ".safetensors")
            save_file({k: v.contiguous().clone() for k, v in sd.items()}, f"{raw}/{new}", metadata={"format": "pt"})
            os.remove(f"{raw}/{f}")
    idx = f"{raw}/pytorch_model.bin.index.json"
    if os.path.exists(idx):
        j = json.load(open(idx))
        j["weight_map"] = {k: v.replace("pytorch_model", "model").replace(".bin", ".safetensors") for k, v in j["weight_map"].items()}
        json.dump(j, open(f"{raw}/model.safetensors.index.json", "w"))
        os.remove(idx)


def main():
    from transformers import AutoTokenizer

    for lang, (repo, rev) in MODELS.items():
        raw = snapshot_download(repo, revision=rev, local_dir=f"/build/{lang}-raw",
                                allow_patterns=["*.json", "*.spm", "*.safetensors", "pytorch_model*.bin"])
        if any(f.endswith(".safetensors") for f in os.listdir(raw)):
            for f in os.listdir(raw):
                if f.endswith(".bin"):
                    os.remove(f"{raw}/{f}")
        else:
            to_safetensors(raw)
        out = f"/models/{lang}"
        subprocess.run(["ct2-transformers-converter", "--model", raw, "--output_dir", out, "--quantization", "int8"], check=True)
        AutoTokenizer.from_pretrained(raw).save_pretrained(f"{out}/tok")
        json.dump({"repo": repo, "revision": rev}, open(f"{out}/source.json", "w"))
        print(f"{lang}: {repo}@{rev[:12]} converted", flush=True)


if __name__ == "__main__":
    main()
