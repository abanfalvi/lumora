import operator
from typing import Annotated, NotRequired

from ....send_backs import SendBackState


class ContentCreatorState(SendBackState):
    influencer_name: str
    voice_name: str
    content_id: str
    img_url: NotRequired[Annotated[list[str], operator.add]]
    audio_url: NotRequired[str]
    audio_duration: NotRequired[float]
    video_url: NotRequired[str]
    lipsynced: NotRequired[str]
