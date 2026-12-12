from typing import List, Protocol, Type, TypeVar
import numpy as np
from pydantic import BaseModel
from .schemas import RolloutTrace

T = TypeVar("T", bound=BaseModel)


class LLMClient(Protocol):
    def complete_structured(self, system_prompt: str, user_prompt: str,
                            response_model: Type[T], temperature: float = 0.0) -> T: ...


class EmbeddingClient(Protocol):
    def embed(self, texts: List[str]) -> np.ndarray: ...


class TaskExecutor(Protocol):
    def run_task(self, task_id: str, rendered_skill: str, *, run_key: str) -> RolloutTrace: ...
