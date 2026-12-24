from langchain.agents import create_agent
from langchain_core.messages import AIMessage, HumanMessage

from src.agents.content_production.specialists.sm_writer_agent.heard_audio import (
    HEARD_NOTE,
    drop_heard_audio,
)
from tests.fakes import ScriptedModel


def test_the_model_hears_audio_once_and_the_history_drops_it():
    seen = []

    class Listening(ScriptedModel):
        def _generate(self, messages, *args, **kwargs):
            seen.append(str([m.content for m in messages]))
            return super()._generate(messages, *args, **kwargs)

    model = Listening(messages=iter([AIMessage(content="heard it")]))
    agent = create_agent(model=model, tools=[], middleware=[drop_heard_audio])
    text = {"type": "text", "text": "The generated speech is the following:"}
    audio = {"type": "audio", "base64": "UklGRg==", "mime_type": "audio/wav"}

    result = agent.invoke({"messages": [HumanMessage(content=[text, audio])]})

    assert "UklGRg==" in seen[0]
    assert result["messages"][0].content == [text, HEARD_NOTE]
    assert len(result["messages"]) == 2
