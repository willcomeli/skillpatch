"""CPU embeddings in a separate venv, leaving existing experiment dependencies intact."""
import argparse
import contextlib
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import sys


def file_hash(path):
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def verify_model(root):
    state = json.loads((root / "model_source.json").read_text())
    for name, expected in state["files"].items():
        if file_hash(root / name) != expected:
            raise ValueError("Frozen embedding model changed: " + name)
    return state


def prepare_model(model_name, root):
    if (root / "model_source.json").exists():
        state = verify_model(root)
        if state["model_name"] != model_name:
            raise ValueError("Embedding directory belongs to a different model")
        return state
    os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
    os.environ.setdefault("HF_HUB_DOWNLOAD_TIMEOUT", "60")
    from fastembed import TextEmbedding
    from huggingface_hub import HfApi, snapshot_download
    descriptions = [d for d in TextEmbedding.list_supported_models() if d["model"] == model_name]
    if len(descriptions) != 1:
        raise ValueError("Unsupported local embedding model")
    description = descriptions[0]
    repo = description["sources"]["hf"]
    endpoint = os.environ.get("HF_ENDPOINT", "https://huggingface.co")
    print("Resolving frozen embedding revision from " + endpoint, file=sys.stderr, flush=True)
    revision = HfApi(endpoint=endpoint, token=False).model_info(repo_id=repo, timeout=15).sha
    root.mkdir(parents=True, exist_ok=True)
    allow = [description["model_file"], "config.json", "tokenizer.json", "tokenizer_config.json",
             "special_tokens_map.json", "vocab.txt", *description.get("additional_files", [])]
    snapshot_download(repo_id=repo, revision=revision, local_dir=str(root), allow_patterns=allow,
                      endpoint=endpoint, token=False, etag_timeout=20)
    required = root / description["model_file"]
    if not required.is_file():
        raise ValueError("Embedding weights were not downloaded")
    files = {str(p.relative_to(root)): file_hash(p) for p in sorted(root.rglob("*"))
             if p.is_file() and ".cache" not in p.relative_to(root).parts and p.name != "model_source.json"}
    state = {"model_name": model_name, "repository": repo, "revision": revision, "download_endpoint": endpoint,
             "files": files, "fastembed": importlib.metadata.version("fastembed")}
    (root / "model_source.json").write_text(json.dumps(state, ensure_ascii=False, sort_keys=True, indent=2) + "\n")
    return state


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", required=True)
    parser.add_argument("--path", type=Path, required=True)
    parser.add_argument("--prepare", action="store_true")
    args = parser.parse_args()
    if args.prepare:
        with contextlib.redirect_stdout(sys.stderr):
            state = prepare_model(args.model, args.path)
        print(json.dumps({"status": "prepared", **state}), flush=True)
        return
    state = verify_model(args.path)
    if state["model_name"] != args.model:
        raise ValueError("Frozen embedding model does not match its configuration")
    from fastembed import TextEmbedding
    with contextlib.redirect_stdout(sys.stderr):
        model = TextEmbedding(model_name=args.model, specific_model_path=str(args.path),
                              local_files_only=True, threads=2)
    packages = {name: importlib.metadata.version(name) for name in ("fastembed", "onnxruntime", "numpy", "tokenizers")}
    print(json.dumps({"status": "ready", "source": state, "packages": packages,
                      "python_executable": sys.executable, "environment_prefix": sys.prefix}), flush=True)
    for line in sys.stdin:
        try:
            request = json.loads(line)
            with contextlib.redirect_stdout(sys.stderr):
                vectors = [v.tolist() for v in model.embed(request["texts"])]
            print(json.dumps({"status": "completed", "vectors": vectors}), flush=True)
        except Exception as error:
            print(str(error), file=sys.stderr, flush=True)
            print(json.dumps({"status": "error"}), flush=True)


if __name__ == "__main__":
    main()
