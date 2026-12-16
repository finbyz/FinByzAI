"""The LangChain chat model of the old engine (LLM and Gemini Cache records). Kept out of
generation.py so the hub and the workflow builder import GenerationPolicy without
LangChain. Remove with LangChain (TASK41818)."""

from langchain_litellm import ChatLiteLLM

from finbyzai.ai.generation import GenerationPolicy


class ProviderChatLiteLLM(ChatLiteLLM):
    thinking_level: str = "Default"

    @property
    def _identifying_params(self):
        return {**super()._identifying_params, "thinking_level": self.thinking_level}

    def completion_with_retry(self, run_manager=None, **kwargs):
        level = kwargs.pop("thinking_level", self.thinking_level)
        params = GenerationPolicy(kwargs.get("model") or self.model).resolve(kwargs, level)
        return super().completion_with_retry(run_manager=run_manager, **params)

    async def acompletion_with_retry(self, run_manager=None, **kwargs):
        level = kwargs.pop("thinking_level", self.thinking_level)
        params = GenerationPolicy(kwargs.get("model") or self.model).resolve(kwargs, level)
        return await super().acompletion_with_retry(run_manager=run_manager, **params)
