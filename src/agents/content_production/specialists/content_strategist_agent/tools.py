import json
import threading
import uuid
from datetime import date, timedelta
from typing import Literal

from dotenv import load_dotenv
from langchain.tools import ToolRuntime, tool
from pydantic import BaseModel, Field

from .....paths import influencer_path
from ....persona_summaries import read_persona
from ...utils import FileEditingTools
from .state import ContentPlanningState

load_dotenv()

_calendar_lock = threading.Lock()


def _generate_short_id(content_calendar: dict) -> str:
    "Generate a short (8-character) id that's easy for an agent to read back and retype exactly, unique within this calendar."
    existing_ids = {
        entry["id"] for entries in content_calendar.values() for entry in entries
    }
    while True:
        candidate = uuid.uuid4().hex[:8]
        if candidate not in existing_ids:
            return candidate


class InfluencerEvent(BaseModel):
    date: str = Field(description="The calendar date this beat happens on, YYYY-MM-DD.")
    beat: Literal["setup", "development", "complication", "payoff", "standalone"] = (
        Field(
            description="This beat's role in the week's arc. 'setup' introduces something the week will follow; "
            "'development'/'complication' carry it forward or add a wrinkle; 'payoff' resolves an earlier setup; "
            "'standalone' is a beat that doesn't need continuity (use sparingly — most days should connect to something)."
        )
    )
    what_happens: str = Field(
        description="The concrete thing happening to/for the influencer this day — specific enough to hand "
        "straight to a calendar entry's `idea`/`notes`, not a vague mood or topic."
    )
    grounded_in: list[str] = Field(
        description="The specific PERSONALITY.md/BACKSTORY.md detail(s) this beat is built on — same grounding "
        "requirement the planning Operating Principles already enforce per entry, just captured earlier."
    )
    callback_to: str | None = Field(
        default=None,
        description="If this beat pays off, references, or escalates an earlier beat in this same journey, the "
        "date (YYYY-MM-DD) of that beat and a one-line note on the connection. None for 'setup' beats.",
    )
    suggested_content_type: Literal["image", "video", "text"] | None = Field(
        default=None,
        description="A hint for the format that best fits this beat; the calendar-entry step may override it.",
    )


class InfluencerJourney(BaseModel):
    theme: str = Field(
        description="The one-short phrase, a couple of words throughline for the X days — the single arc every beat serves, "
        "Every InfluencerEvent should visibly serve this."
    )
    week_start: str = Field(
        description="The first date this journey covers, YYYY-MM-DD."
    )
    arc: list[InfluencerEvent] = Field(
        description="1-3 beats per day across the 7-day window, ordered chronologically. Beats should reference "
        "each other (via callback_to) often enough that reading the week in order reads as one story, not seven "
        "unrelated ideas that happen to share a theme."
    )


class AgentTools:
    @tool
    @staticmethod
    def add_calendar_entry(
        date: str,
        idea: str,
        content_type: Literal["image", "video", "text"],
        platforms: list[Literal["instagram", "thread"]],
        runtime: ToolRuntime[None, ContentPlanningState],
        notes: str = "",
    ) -> str:
        "Add a new content idea to the influencer's CALENDAR.json under the given date (YYYY-MM-DD). A date may hold multiple entries."
        influencer_name = runtime.state.get("influencer_name")
        calendar_path = influencer_path(influencer_name, "CALENDAR.json")

        with _calendar_lock:
            with open(calendar_path, encoding="utf-8") as f:
                content_calendar = json.load(f)

            content_calendar.setdefault(date, []).append(
                {
                    "id": _generate_short_id(content_calendar),
                    "theme": idea,
                    "content_type": content_type,
                    "platforms": platforms,
                    "status": "PLANNED",
                    "caption": "",
                    "asset_links": [],
                    "notes": notes,
                }
            )

            with open(calendar_path, "w", encoding="utf-8") as f:
                json.dump(content_calendar, f, indent=2)

        return f"Entry has been added successfully for {date}!"

    @tool
    @staticmethod
    def edit_calendar_entry(
        date: str,
        id: str,
        runtime: ToolRuntime[None, ContentPlanningState],
        idea: str | None = None,
        content_type: Literal["image", "video", "text"] | None = None,
        platforms: list[Literal["instagram", "thread"]] | None = None,
        notes: str | None = None,
        caption: str | None = None,
        asset_links: list[str] | None = None,
    ):
        "Update one or more fields of an existing CALENDAR.json entry, identified by its date and id. Only the fields you pass are changed."
        influencer_name = runtime.state.get("influencer_name")
        calendar_path = influencer_path(influencer_name, "CALENDAR.json")

        with _calendar_lock:
            with open(calendar_path, encoding="utf-8") as f:
                content_calendar = json.load(f)

            entry = next(
                (e for e in content_calendar.get(date, []) if e["id"] == id), None
            )
            if entry is None:
                return f"No entry found with id {id} on {date}"

            updates = {
                "theme": idea,
                "content_type": content_type,
                "platforms": platforms,
                "notes": notes,
                "caption": caption,
                "asset_links": asset_links,
            }
            entry.update({k: v for k, v in updates.items() if v is not None})

            with open(calendar_path, "w", encoding="utf-8") as f:
                json.dump(content_calendar, f, indent=2)

        return f"Entry {id} on {date} updated successfully!"

    @tool
    @staticmethod
    def list_upcoming_contents(
        n_contents: int, runtime: ToolRuntime[None, ContentPlanningState]
    ):
        "List the next n_contents calendar entries that have not yet been marked POSTED"
        influencer_name = runtime.state.get("influencer_name")
        calendar_path = influencer_path(influencer_name, "CALENDAR.json")

        with open(calendar_path, encoding="utf-8") as f:
            content_calendar = json.load(f)

        upcoming = [
            {"date": date, **entry}
            for date, entries in content_calendar.items()
            for entry in entries
            if entry["status"] != "POSTED"
        ]

        return f"The following {n_contents} content(s) are coming up next:\n {upcoming[:n_contents]}"

    @tool
    @staticmethod
    def read_persona_info(
        identity: Literal["PERSONALITY", "BACKSTORY"],
        runtime: ToolRuntime[None, ContentPlanningState],
    ) -> str:
        "Read the influencer's PERSONALITY.md or BACKSTORY.md file content"
        influencer_name = runtime.state.get("influencer_name")

        return read_persona(runtime.store, influencer_name, identity)

    @tool
    @staticmethod
    def get_current_date() -> str:
        "Get today's date as a YYYY-MM-DD string"
        return str(date.today())

    @tool
    @staticmethod
    def save_influencer_journey(
        journey: InfluencerJourney, runtime: ToolRuntime[None, ContentPlanningState]
    ):
        "Save the journey the influencer is going to take in the next X days"
        influencer_name = runtime.state.get("influencer_name")
        today = date.today()

        [
            runtime.store.put(
                (influencer_name, "influencer_journey", journey.theme),
                str(today + timedelta(days=idx)),
                {
                    "date": event.date,
                    "beat": event.beat,
                    "what_happens": event.what_happens,
                    "grounded_in": event.grounded_in,
                    "callback_to": event.callback_to,
                    "suggested_content_type": event.suggested_content_type,
                },
            )
            for idx, event in enumerate(journey.arc)
        ]

    @tool
    @staticmethod
    def load_influencer_journey(
        runtime: ToolRuntime[None, ContentPlanningState],
    ) -> str:
        "Load the saved journey to use it when writing the content calendar"
        influencer_name = runtime.state.get("influencer_name")
        result = runtime.store.search((influencer_name, "influencer_journey"))

        return "\n\n".join(
            f"Theme of this journey entry: {item.namespace[-1]}\n"
            f"Period: {item.key}\n"
            f"Content: {json.dumps(item.value)}"
            for item in result
        )

    @tool
    @staticmethod
    def content_strategy(
        runtime: ToolRuntime[None, ContentPlanningState],
        edit: bool = True,
        strategy: str = "",
    ):
        "Read or edit the content strategy for this influencer. Provide the strategy parameter only if you want to edit/append new content."
        influencer_name = runtime.state.get("influencer_name")
        filepath = influencer_path(influencer_name, "CONTENT_STRATEGY.md")
        if edit:
            return FileEditingTools.append_filecontent(strategy, filepath)
        else:
            return FileEditingTools.read_file(filepath)
