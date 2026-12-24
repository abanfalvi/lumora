"""A scripted chat model for tests that drive a real agent loop."""

from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage


class ScriptedModel(GenericFakeChatModel):
    """Answers with the given messages in order, whatever it is asked."""

    def bind_tools(self, tools, **kwargs):
        return self


def scripted(*messages: AIMessage) -> ScriptedModel:
    return ScriptedModel(messages=iter(messages))


def calls(tool_name: str, args: dict) -> AIMessage:
    return AIMessage(
        content="", tool_calls=[{"name": tool_name, "args": args, "id": "call-1"}]
    )
