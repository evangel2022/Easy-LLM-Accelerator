"""Inference backend abstraction. Runtime depends on this contract, not llama.cpp."""
from .base import Backend, BackendLoadResult, BackendLoadSpec
from .llama_cpp import LlamaCppBackend
from .mock import MockBackend

__all__ = ["Backend", "BackendLoadResult", "BackendLoadSpec", "BackendUnavailableError",
           "LlamaCppBackend", "MockBackend"]
