"""Adapters for the existing agent harness and an isolated CPU embedding worker."""
from pathlib import Path
from dataclasses import asdict
import json
import select
import subprocess
import numpy as np

from .schemas import digest
from .store import read_json, write_once


class HarnessStructuredLLM:
    backend_name = "harness"

    def __init__(self, config, environment, output, retries=2, guard=None, progress=print):
        self.config, self.environment = config, dict(environment)
        self.output, self.retries, self.guard, self.progress = Path(output), retries, guard, progress
        self.output.mkdir(parents=True, exist_ok=True)

    def complete_structured(self, system_prompt, user_prompt, response_model, temperature=0.0):
        from set_up.environment import redact, secret_values
        request = {"system_prompt": system_prompt, "user_prompt": user_prompt,
                   "response_schema": response_model.model_json_schema(), "temperature": temperature,
                   "agent": asdict(self.config.agent), "backend": self.backend_name}
        secrets = secret_values(self.environment)
        if redact(request, secrets) != request:
            raise ValueError("Known credentials appear in method inputs")
        key = digest(json.dumps(request, ensure_ascii=False, sort_keys=True))[7:]
        root = self.output / key
        write_once(root / "request.json", request)
        if self.guard is not None:
            self.guard()
        result = root / "validated.json"
        if result.exists():
            return response_model.model_validate(read_json(result))
        attempts = sorted(root.glob("attempt-*"))
        # Reuse a valid report left just before a controller interruption.
        for attempt in attempts:
            saved = attempt / "response.json"
            if saved.is_file():
                try:
                    parsed = response_model.model_validate(read_json(saved))
                except ValueError:
                    continue
                write_once(result, parsed)
                return parsed
        correction = None
        for retry in range(self.retries + 1):
            number = len(sorted(root.glob("attempt-*"))) + 1
            attempt = root / f"attempt-{number:04d}"
            materials = {**request, "validation_feedback": correction}
            environment = {**self.environment, "LLM_TEMPERATURE": str(temperature)}
            if self.progress:
                self.progress(f"[v3 method] {response_model.__name__}: attempt {number}", flush=True)
            try:
                payload = self._generate(materials, attempt, environment)
                parsed = response_model.model_validate(payload)
            except ValueError as error:
                correction = redact(str(error), secrets)
                if any(token in correction.lower() for token in
                       ("known credential", "changed input materials", "outside its workspace")):
                    raise
                write_once(attempt / "schema_error.json", {"error": redact(correction, secrets)})
                if retry == self.retries:
                    raise ValueError("Method agent repeatedly returned an invalid structured result: " + str(root)) from error
                continue
            if self.guard is not None:
                self.guard()
            write_once(result, parsed)
            return parsed
        raise AssertionError("Unreachable structured completion state")

    def _generate(self, materials, attempt, environment):
        from method.skillpatch.session import run_session
        return run_session(self.config, materials, {}, attempt, environment)


class MethodTransportError(RuntimeError):
    """The configured method model/endpoint failed, without inventing a diagnosis."""


class StreamingStructuredLLM(HarnessStructuredLLM):
    """One streaming GPT request per structured inference, without tool-agent turns."""
    backend_name = "chat_completions_sse"

    def _generate(self, materials, attempt, environment):
        from openai import OpenAI, OpenAIError
        from harness.agent_client import parse_json_object
        from method_input_adapters.chat_compat import api_model_name
        from set_up.environment import redact, secret_values
        attempt.mkdir(parents=True, exist_ok=False)
        write_once(attempt / "request.json", materials)
        secrets = secret_values(environment)
        system = materials["system_prompt"] + "\nReturn only one JSON object matching this schema:\n" + json.dumps(materials["response_schema"], ensure_ascii=False)
        user = materials["user_prompt"]
        if materials.get("validation_feedback"):
            user += "\n\nPrevious output validation feedback (correct the format):\n" + materials["validation_feedback"]
        kwargs = {"model": api_model_name(self.config.agent.model),
                  "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                  "temperature": materials["temperature"], "stream": True,
                  "stream_options": {"include_usage": True}}
        write_once(attempt / "wire_settings.json", {"model": kwargs["model"], "stream": True,
            "temperature": kwargs["temperature"], "output_token_limit": "omitted; provider default"})
        pieces, finish, usage = [], None, None
        try:
            with OpenAI(api_key=environment[self.config.agent.api_key_env],
                        base_url=self.config.agent.base_url, timeout=self.config.agent.timeout_sec,
                        max_retries=2) as client:
                with client.chat.completions.create(**kwargs) as stream:
                    for chunk in stream:
                        if chunk.usage is not None:
                            usage = chunk.usage.model_dump()
                        for choice in chunk.choices:
                            if choice.delta.content:
                                pieces.append(choice.delta.content)
                            if choice.finish_reason is not None:
                                finish = choice.finish_reason
        except OpenAIError as error:
            message = redact(str(error), secrets)
            write_once(attempt / "transport_error.json", {"error": message, "error_type": type(error).__name__})
            raise MethodTransportError(message) from None
        text = "".join(pieces).strip()
        if redact(text, secrets) != text:
            raise ValueError("Known credential appears in method output")
        write_once(attempt / "response_text.json", {"text": text})
        write_once(attempt / "model_response.json", {"finish_reason": finish, "content_chars": len(text), "usage": usage})
        if finish != "stop" or not text:
            raise ValueError("Method returned an incomplete structured response")
        lines = text.splitlines()
        if len(lines) >= 3 and lines[0].strip() in {"```", "```json"} and lines[-1].strip() == "```":
            text = "\n".join(lines[1:-1])
        payload = parse_json_object(text)
        write_once(attempt / "response.json", payload)
        return payload


class LocalEmbeddingClient:
    def __init__(self, python, model_name, model_path, output):
        self.output, self.cache = Path(output), {}
        self.output.mkdir(parents=True, exist_ok=True)
        self.log = (self.output / "worker.log").open("a")
        command = [str(python), "-u", "-m", "method.skillpatchv3.embedding_worker",
                   "--model", model_name, "--path", str(model_path)]
        self.process = subprocess.Popen(command, cwd=Path(__file__).resolve().parents[2],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.log, text=True, bufsize=1)
        self.fingerprint = self._receive(180)
        if self.fingerprint.get("status") != "ready":
            self.close()
            raise ValueError("Embedding worker did not initialize; inspect worker.log")
        write_once(self.output / "fingerprint.json", self.fingerprint)

    def _receive(self, timeout):
        ready, _, _ = select.select([self.process.stdout], [], [], timeout)
        if not ready:
            raise TimeoutError("Embedding worker timed out")
        line = self.process.stdout.readline()
        if not line:
            raise RuntimeError("Embedding worker exited; inspect " + str(self.output / "worker.log"))
        result = json.loads(line)
        if result.get("status") == "error":
            raise RuntimeError("Embedding worker failed; inspect its local log")
        return result

    def embed(self, texts):
        missing = list(dict.fromkeys(t for t in texts if t not in self.cache))
        if missing:
            self.process.stdin.write(json.dumps({"texts": missing}, ensure_ascii=False) + "\n")
            self.process.stdin.flush()
            response = self._receive(120)
            vectors = np.asarray(response["vectors"], dtype=float)
            if vectors.ndim != 2 or len(vectors) != len(missing) or not np.isfinite(vectors).all():
                raise ValueError("Invalid embedding worker result")
            for text, vector in zip(missing, vectors):
                self.cache[text] = vector
        return np.asarray([self.cache[text] for text in texts])

    def close(self):
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        self.log.close()
