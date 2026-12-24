from typing import NotRequired

from ....send_backs import SendBackState


class PersonalityState(SendBackState):
    influencer_name: str
    voice_name: NotRequired[str]
    artifact: NotRequired[str]
