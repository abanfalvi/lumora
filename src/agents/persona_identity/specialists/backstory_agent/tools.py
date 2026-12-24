from dotenv import load_dotenv
from langchain.tools import ToolRuntime, tool

from .....paths import influencer_path
from ...utils import FileEditingTools, check_previous_influencers_persona
from .state import BackstoryState

load_dotenv()


class AgentTools:
    @tool
    @staticmethod
    def read_influencer_backstory(runtime: ToolRuntime[None, BackstoryState]) -> str:
        "Read the influencer's BACKSTORY.md file content"
        influencer_name = runtime.state.get("influencer_name")
        influencer_folder = influencer_path(influencer_name)
        if influencer_name:
            return FileEditingTools.read_file(
                influencer_path(influencer_name, "BACKSTORY.md")
            )
        else:
            with open(influencer_folder / "BACKSTORY.md", "w") as f:
                f.write("")
            return FileEditingTools.read_file(
                influencer_path(influencer_name, "BACKSTORY.md")
            )

    @tool
    @staticmethod
    def append_content(content: str, runtime: ToolRuntime[None, BackstoryState]) -> str:
        "Append new content to the end of the influencer's BACKSTORY.md file"
        influencer_name = runtime.state.get("influencer_name")
        return FileEditingTools.append_filecontent(
            content, filepath=influencer_path(influencer_name, "BACKSTORY.md")
        )

    @tool
    @staticmethod
    def edit_influencer_backstory(
        to_replace: str, replace_with: str, runtime: ToolRuntime[None, BackstoryState]
    ) -> str:
        "Replace an exact snippet of text in the influencer's BACKSTORY.md file with new text"
        influencer_name = runtime.state.get("influencer_name")
        return FileEditingTools.edit_filecontent(
            to_replace,
            replace_with,
            filepath=influencer_path(influencer_name, "BACKSTORY.md"),
        )

    @tool
    @staticmethod
    def check_existing_influencers(runtime: ToolRuntime[None, BackstoryState]) -> str:
        "Check the already-designed character/personality/backstory summaries of every other existing influencer, so this one's life story, hometown, career path, and interests aren't too similar to any of them. Call before finalizing the Life Timeline and Consistency Anchors."
        influencer_name = runtime.state.get("influencer_name")
        return check_previous_influencers_persona(influencer_name, runtime.store)
